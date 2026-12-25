"""Deliver committed comparison observations without holding up C5 polling."""
import http.client
import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4


ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')


def bind_comparison(value, frequencies, clock_id):
    if not isinstance(value, dict):
        raise ValueError('比較設定はJSONオブジェクトで指定してください')
    binding = {}
    for name in ('raceRunId', 'sourceId', 'checkpointId', 'participantId'):
        item = value.get(name)
        if not isinstance(item, str) or not ID.fullmatch(item):
            raise ValueError(f'比較設定の {name} が不正です')
        binding[name] = item
    slot = value.get('rfSlot')
    revision = value.get('mappingRevision')
    if type(slot) is not int or not 0 <= slot < len(frequencies):
        raise ValueError('比較設定のRF枠が不正です')
    if type(revision) is not int or not 1 <= revision <= 2147483647:
        raise ValueError('比較設定の割当の版が不正です')
    if value.get('frequencyMHz') != frequencies[slot]:
        raise ValueError('比較用の周波数が現在のRF枠と一致しません')
    return dict(binding, rfSlot=slot, mappingRevision=revision,
                frequencyMHz=frequencies[slot], clockId=clock_id)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PassageDelivery:
    def __init__(self, root, url, token):
        parsed = urlsplit(url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path != '/api/v1/passage-observations' or parsed.query or parsed.fragment):
            raise ValueError('C5_PASSAGE_URL must name the comparison observation endpoint')
        if not token or not token.isascii() or not re.fullmatch(r'[!-~]{1,256}', token):
            raise ValueError('C5_PASSAGE_TOKEN must be set to the receiver token')
        self.root = Path(root)
        self.db_path = self.root / 'passage-delivery.sqlite3'
        self.url = url
        self.token = token
        self.clock_id = uuid4().hex
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.run, name='passage-delivery', daemon=True)
        self.status = dict(enabled=True, pending=0, stored=0, rejected=0)
        self.ignored = set()

    def start(self):
        self.thread.start()

    def close(self):
        self.stopping.set()
        self.thread.join(timeout=3)

    def database(self):
        db = sqlite3.connect(self.db_path)
        try:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=FULL;
                CREATE TABLE IF NOT EXISTS cursors (
                    recording TEXT PRIMARY KEY, seq INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outbox (
                    ordinal INTEGER PRIMARY KEY, race TEXT NOT NULL, source TEXT NOT NULL,
                    event TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                    created REAL NOT NULL, due REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
                    error TEXT, UNIQUE (race, source, event)
                );
                CREATE INDEX IF NOT EXISTS outbox_due ON outbox(state, due);
            """)
            return db
        except Exception:
            db.close()
            raise

    def import_archive(self, db, archive):
        cursor = db.execute('SELECT seq FROM cursors WHERE recording=?', (archive.name,)).fetchone()
        try:
            with closing(sqlite3.connect(archive.as_uri() + '?mode=ro', uri=True, timeout=.2)) as source:
                source.execute('BEGIN')
                entry = source.execute('SELECT data FROM metadata WHERE id=1').fetchone()
                if entry is None:
                    return
                metadata = json.loads(entry[0])
                binding = (metadata.get('context') or {}).get('passageComparison')
                if metadata.get('schema') != 'c5-native-recording/1' or not binding:
                    self.ignored.add(archive)
                    return
                previous_seq = cursor[0] if cursor else 0
                committed_seq = source.execute('SELECT max(seq) FROM rows').fetchone()[0] or 0
                rows = source.execute(
                    'SELECT seq, slot, data FROM rows WHERE seq>? AND kind=? ORDER BY seq LIMIT 64',
                    (previous_seq, 'pass')).fetchall()
        except sqlite3.OperationalError:
            # A just-created archive can be visible before its schema commits.
            return
        with db:
            for _, slot, row in rows:
                event = json.loads(row)['data']
                if event.get('accepted') is not True or slot != binding['rfSlot']:
                    continue
                if event.get('mhz') != binding['frequencyMHz']:
                    raise ValueError('Committed pass frequency differs from its comparison binding')
                # An RH report received after arming can describe a peak from
                # before arming. Use the archive's monotonic clock, including
                # both ends, at the same precision as Writer's duration.
                peak = event['peakMonotonic']
                start = metadata['startMonotonic']
                if peak < start or round(peak - start, 6) > metadata['duration']:
                    continue
                payload = dict(binding, schemaVersion=1, eventId=event['id'],
                               peakMonotonicMs=round(peak * 1000),
                               usbRttMs=round(event['rttMs'], 3))
                raw = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False)
                identity = (payload['raceRunId'], payload['sourceId'], payload['eventId'])
                previous = db.execute('SELECT body FROM outbox WHERE race=? AND source=? AND event=?',
                                      identity).fetchone()
                if previous is None:
                    db.execute('INSERT INTO outbox(race,source,event,body,created) VALUES (?,?,?,?,?)',
                               (*identity, raw, time.time()))
                elif previous[0] != raw:
                    raise ValueError('A comparison event ID has conflicting content')
            next_seq = rows[-1][0] if len(rows) == 64 else committed_seq
            if next_seq > previous_seq:
                db.execute('INSERT OR REPLACE INTO cursors(recording,seq) VALUES (?,?)',
                           (archive.name, next_seq))
        if len(rows) < 64 and metadata.get('status') != 'recording':
            self.ignored.add(archive)

    def attempt(self, db):
        row = db.execute(
            "SELECT ordinal,race,source,event,body,attempts FROM outbox "
            "WHERE state='pending' AND due<=? ORDER BY ordinal LIMIT 1", (time.time(),)).fetchone()
        if row is None:
            return
        number, race, source, event, body, attempts = row
        request = urllib.request.Request(self.url, body.encode(), headers={
            'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.token
        }, method='POST')
        state, error = 'pending', None
        try:
            with self.opener.open(request, timeout=2) as response:
                ack = json.loads(response.read(8193))
                if (isinstance(ack, dict) and (response.status, ack.get('status')) in
                        ((201, 'stored'), (200, 'duplicate')) and
                        (ack.get('raceRunId'), ack.get('sourceId'), ack.get('eventId')) == (race, source, event)):
                    state = 'stored'
                else:
                    error = 'invalid_ack'
        except urllib.error.HTTPError as failure:
            with failure:
                status = failure.code
            error = f'http_{status}'
            if status not in (408, 429) and status < 500:
                state = 'rejected'
        except (OSError, ValueError, http.client.HTTPException):
            error = 'no_valid_ack'
        with db:
            db.execute('UPDATE outbox SET state=?, error=?, attempts=?, due=? WHERE ordinal=?',
                       (state, error, attempts + 1, time.time() + min(30, .5 * 2 ** min(attempts, 6)), number))

    def cycle(self, db):
        archive_error = None
        for archive in (self.root / 'recordings').resolve().glob('*.sqlite3'):
            if archive not in self.ignored:
                try:
                    self.import_archive(db, archive)
                except (ValueError, KeyError, TypeError, sqlite3.DatabaseError):
                    archive_error = 'comparison_archive_read_failed'
        self.attempt(db)
        grouped = dict(db.execute('SELECT state, count(*) FROM outbox GROUP BY state'))
        oldest = db.execute("SELECT min(created) FROM outbox WHERE state='pending'").fetchone()[0]
        failure = db.execute('SELECT error FROM outbox WHERE error IS NOT NULL ORDER BY ordinal DESC LIMIT 1').fetchone()
        self.status = dict(enabled=True, pending=grouped.get('pending', 0), stored=grouped.get('stored', 0),
                           rejected=grouped.get('rejected', 0),
                           oldestSeconds=round(max(0, time.time() - oldest), 1) if oldest is not None else None,
                           lastError=archive_error or (failure[0] if failure else None))

    def run(self):
        while not self.stopping.is_set():
            try:
                with closing(self.database()) as db:
                    while not self.stopping.is_set():
                        self.cycle(db)
                        self.stopping.wait(.2)
            except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as failure:
                self.status = dict(self.status, lastError='delivery_store_' + type(failure).__name__)
                self.ignored.clear()
                self.stopping.wait(1)
