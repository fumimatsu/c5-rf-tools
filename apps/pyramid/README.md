# C5 Pyramid Monitor 0.2.6

AI Pyramid-Pro / Ubuntu 22.04 / Python 3.10 + system pySerial 3.5.
Target: a XIAO ESP32-C5 running C5MK 1.2.5+xiaoc5, selected by USB serial.

## Running

`python3 server.py --serial <C5_SERIAL> --data .local/data --bind 127.0.0.1 --port 8765`

[Setup and deployment](../../docs/development.md). For LAN operation pass --bind 0.0.0.0.
Version 0.2.2 introduced the portable serial/environment settings.
[Scanner archives, independent labels, data export and verification](docs/0.2.2-recording-labels.md).

The optional EC service displays the four channel slots on the side bars. Version 0.2.5 adds a two-step top-button gesture for background capture and status on the top LEDs. The physical mapping, settings, and rollback are in the [LED meter notes](../../docs/pyramid-led-meter.md). The Jet palette and LAN address fix were verified in [0.2.3](../../docs/jet-waterfalls.md).

The systemd unit runs with DynamicUser and dialout, owns only this C5 serial
device, and stores config, background and trial passes in its StateDirectory.
The serial number is checked, not just Espressif VID/PID. Disconnect/reconnect
returns to monitor with timing disarmed and background adoption cleared.
HTTP is LAN-only operational software; no Internet exposure or cloud service
is configured. Control POSTs require the page token and matching Host/Origin.
No C5 flashing, arbitrary shell commands or arbitrary filesystem APIs exist.

## Modes

- Monitor: four selectable R/A/B/E/F channels. Equal-frequency aliases cannot
  occupy multiple seats. Linear-power averages in 100ms bins; missing/flagged
  samples remain missing. Receiver dB is not calibrated dBm or video quality.
- Spectrum/WF: 5645-5917MHz; 4MHz (69 points) or 2MHz (137). Measures eight
  frequencies per batch, checks returned frequencies, settles 25ms and collects
  25ms per batch. Straight segments and visible sample dots, no Gaussian peaks.
  Changing mode/profile clears the displayed spectrum/waterfall epoch.
- Background: explicit all-VTX-off confirmation, five complete 2MHz sweeps.
  Only complete valid sweeps can replace the previous background. Saved context
  includes device, firmware and g30/o10/bw1/n256. Old background is not adopted
  automatically; placement/antenna/environment still need operator confirmation.
- Timing trial: C5 native RotorHazard API36, four selected seats and four disabled
  seats. Enter/Exit are RH 1-254 units, NOT receiver dB. Polls validate checksums,
  selected index, frequencies and threshold readback. No simultaneous sweep.
  C5 decides crossing and plateau-midpoint time; host subtracts reported peak age
  from the request midpoint, retaining RTT in each event. 1ms protocol resolution
  is not a verified 1ms physical timing accuracy. A delayed poll/counter jump
  produces a rejected event and resets the interval baseline. First pass has
  no interval. Minimum-interval rejection does not advance the accepted baseline.
  USB loss, reconfiguration or restart disarms trial recording. Browser closure
  does not stop the service. Clock mapping across separate gates is unimplemented.

`passes.jsonl` contains local experimental events, including rejection reasons.

## Optional comparison delivery (0.2.6)

Delivery is off by default. Standard UI recordings remain local. This option
requires a separately configured comparison receiver on a trusted network.
Do not assume a standard race application provides this endpoint. No official
laps or standings are written by the monitor.

1. Set `C5_PASSAGE_URL` (HTTP or HTTPS, path `/api/v1/passage-observations`)
   and `C5_PASSAGE_TOKEN` in the service environment. Keep credentials off the
   command line and out of the repository. Use HTTPS where available.
2. Prepare the receiver's comparison run and use the existing authenticated
   control request `POST /api/control` in live RH timing mode. Set `action`
   to `arm`, `purpose` to `observation` and `comparison` to the returned
   mapping with `raceRunId`, `sourceId`, `checkpointId`, `participantId`,
   `rfSlot` (0–3), `frequencyMHz` and `mappingRevision` (positive integer).
   One mapping applies to one slot in this recording. Use a new run for a rerun.
3. Check `passageDelivery` in `GET /api/state`. The worker reads committed
   native rows and queues accepted peaks from the assigned slot within the
   recording interval. Local recording boundaries are independent of race
   GO and STOP. Receipt or delivery can be later than the peak. Out-of-range
   peaks remain in the recording. The original event is never rewritten.

The local `passage-delivery.sqlite3` queue survives service restarts. A
matching 201 stored or 200 duplicate acknowledgment completes delivery.
Missing acknowledgments, timeouts, 429 and server errors retry with the same
identity and payload. Rejected events stay available for inspection. Check
pending deliveries before changing the destination. To disable the worker,
remove both settings and restart between recordings.

## Verification

`python3 -m unittest -v test_protocol test_recording test_portability test_scanner test_scanner_http test_led_meter test_background_button test_passage_delivery`

Tests cover CRC failure/resynchronization, truncated frames, counter wrap,
late/multiple events, minimum interval, missing controls, duplicate frequencies,
stale values and explicit adoption of a saved background. `node --check ui.js` and `node --check labels-ui.js` checks the browser script. Actual Pyramid USB, mode switching, HTTP UI and physical
RF/gate validation must be recorded separately; no simulation is shown as RF.

Licence and original protocol attribution: NOTICE.txt.

## 0.2.0: native archive and desktop review

Four channel panels, thresholds and timed extrema remain visible beside recording
selection and live diagnostics. Layout expands above 2200px; smaller screens stack.
In 計測・記録, 計測履歴を記録開始 starts a session; 記録停止 finalizes it.
Select an archive in the right column and choose 選択記録を再生. Seeking and 1x
playback only read the saved session and do not reconfigure or stop the receiver.
Live service/recording diagnostics remain labelled live during replay.

Each session is a SQLite database in StateDirectory/recordings, schema
c5-native-recording/1. It contains settings, serial/firmware, host monotonic origin,
raw 16-byte RH snapshots, counter/age/peak/nadir/crossing, timed history extrema,
host receipt time/RTT, surrounding C5 millisecond clock reads, and detector events.
The C5 clock bracket is diagnostic, not a proven cross-device synchronization.
Clock wrap is unsigned 32-bit. Saturated ages, inconsistent held spans or >100ms
clock windows are flagged. >500ms poll gaps break drawn lines; existing >1s pass
gap rejection remains unchanged. History extrema are selected snapshots, not all
1kHz samples; replay never reruns the native detector or tests new thresholds.

The bounded asynchronous sample writer commits approximately every 0.5s. Queue
overflow increments dropped and preserves sequence gaps; such archives finish
incomplete. Storage failures are visible and stop recording. Graceful service stop
drains the queue. Abrupt power loss can lose the latest uncommitted fraction;
unfinished archives are shown interrupted. No deletion/retention job is enabled.
Monitor disk space before long sessions. The legacy passes.jsonl event append
remains for the previous download path.

GET /api/recordings lists the latest 40 sessions; /<id>/window returns a bounded
read-only window (maximum 12000 rows with explicit truncated flag). /<id>/export
downloads NDJSON including metadata. Archives retain channel/threshold context.
The paragraph above describes the retained native format. Version 0.2.2 adds independent human labels and a separate scanner format; see the linked 0.2.2 contract. Physical gate timing accuracy remains untested.
