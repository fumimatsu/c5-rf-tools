import json
import sqlite3
import tempfile
import time
import unittest
import urllib.error
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock

from passage_delivery import PassageDelivery, bind_comparison
from recording import Recordings
from server import Monitor


URL = 'http://127.0.0.1:8124/api/v1/passage-observations'
BINDING = dict(raceRunId='run-a', sourceId='pyramid-test', checkpointId='CP1',
               participantId='pilot-01', rfSlot=2, mappingRevision=1, frequencyMHz=5780)
PASS = dict(id='pass-001', accepted=True, mhz=5780, peakMonotonic=183.421, rttMs=2.6)


class PassageDeliveryTests(unittest.TestCase):
    def setUp(self):
        volume = tempfile.TemporaryDirectory()
        self.addCleanup(volume.cleanup)
        self.root = Path(volume.name)
        self.delivery = PassageDelivery(self.root, URL, 'fixture-token')
        self.recordings = Recordings(self.root / 'recordings')
        self.addCleanup(self.recordings.shutdown)

    def archive(self):
        binding = bind_comparison(BINDING, [5685, 5705, 5780, 5820], self.delivery.clock_id)
        rid = self.recordings.start(dict(passageComparison=binding))
        self.recordings.append('pass', PASS, 2)
        self.recordings.append('pass', dict(PASS, id='rejected', accepted=False), 2)
        self.recordings.append('pass', dict(PASS, id='unmapped'), 0)
        self.recordings.shutdown()
        return (self.recordings.root / (rid + '.sqlite3')).resolve()

    def ack(self, status=201, result='stored', event_id='pass-001'):
        response = MagicMock()
        response.status = status
        response.read.return_value = json.dumps(dict(status=result, raceRunId='run-a',
                                                     sourceId='pyramid-test', eventId=event_id)).encode()
        response.__enter__.return_value = response
        return response

    def test_reads_committed_accepted_pass_once_and_preserves_timestamp(self):
        archive = self.archive()
        before = archive.read_bytes()
        with closing(self.delivery.database()) as db:
            self.delivery.import_archive(db, archive)
            self.delivery.import_archive(db, archive)
            rows = db.execute('SELECT body,state FROM outbox').fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][1], 'pending')
            event = json.loads(rows[0][0])
            self.assertEqual(event['peakMonotonicMs'], 183421)
            self.assertEqual(event['raceRunId'], 'run-a')
            self.assertEqual(event['clockId'], self.delivery.clock_id)
        self.assertEqual(archive.read_bytes(), before)

    def test_lost_ack_retries_original_body_after_process_restart(self):
        archive = self.archive()
        with closing(self.delivery.database()) as db:
            self.delivery.import_archive(db, archive)
            self.delivery.opener = MagicMock()
            self.delivery.opener.open.side_effect = OSError('lost ACK')
            self.delivery.attempt(db)
            before = self.delivery.opener.open.call_args.args[0].data
            self.assertEqual(db.execute('SELECT state FROM outbox').fetchone()[0], 'pending')
            with db:
                db.execute('UPDATE outbox SET due=0')
        resumed = PassageDelivery(self.root, URL, 'fixture-token')
        with closing(resumed.database()) as db:
            resumed.import_archive(db, archive)
            resumed.opener = MagicMock()
            resumed.opener.open.return_value = self.ack(200, 'duplicate')
            resumed.attempt(db)
            self.assertEqual(resumed.opener.open.call_args.args[0].data, before)
            self.assertEqual(db.execute('SELECT state,attempts FROM outbox').fetchall(), [('stored', 2)])

    def test_ack_identity_and_storage_failure_leave_event_pending(self):
        archive = self.archive()
        with closing(self.delivery.database()) as db:
            self.delivery.import_archive(db, archive)
            self.delivery.opener = MagicMock()
            self.delivery.opener.open.return_value = self.ack(event_id='wrong')
            self.delivery.attempt(db)
            self.assertEqual(db.execute('SELECT state,error FROM outbox').fetchone(), ('pending', 'invalid_ack'))
            with db:
                db.execute('UPDATE outbox SET due=0')
            self.delivery.opener.open.side_effect = urllib.error.HTTPError(URL, 503, 'fixture', {}, None)
            self.delivery.attempt(db)
            self.assertEqual(db.execute('SELECT state,error FROM outbox').fetchone(), ('pending', 'http_503'))

    def test_comparison_arm_requires_live_rh_and_matching_binding(self):
        monitor = Monitor(self.root / 'service', '00:00:00:00:00:01', passage_url=URL, passage_token='fixture-token')
        self.addCleanup(monitor.recordings.shutdown)
        monitor.state['connection'] = 'live'
        monitor.mode = 'monitor'
        with self.assertRaises(ValueError):
            monitor.request(dict(action='arm', comparison=BINDING))
        monitor.mode = 'timing'
        with self.assertRaises(ValueError):
            monitor.request(dict(action='arm', comparison=dict(BINDING, frequencyMHz=5820)))
        with self.assertRaises(ValueError):
            monitor.request(dict(action='arm', purpose='software_test', comparison=BINDING))
        monitor.request(dict(action='arm', comparison=BINDING))
        monitor.apply(None, None, monitor.commands.get_nowait())
        self.assertTrue(monitor.state['timingArmed'])
        self.assertEqual(monitor.recordings.last.meta['context']['passageComparison']['raceRunId'], 'run-a')


if __name__ == '__main__':
    unittest.main()
