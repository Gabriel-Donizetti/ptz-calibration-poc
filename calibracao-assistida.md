# PTZ geographic calibration proof of concept

For the reproducible Python vision algorithm, offline replay, API sampling and
auditable reports, see [REPRODUCIBLE.md](REPRODUCIBLE.md). Its separate
`north_experiment.py run` never moves the camera or applies a calibration.
The explicit `capture-opposite` mode temporarily moves Pan by 180 degrees and
verifies restoration; see the guide for its exclusive-control prerequisite.

Python 3.10+ CLI for assisted calibration of a Hikvision camera. No third-party
packages, database, MCU services, or firmware changes are required. Use a fixed
reference that you can identify in both the video and a geographic map.

The camera's native zero stays unchanged. This tool calculates a logical north,
optionally moves the camera there, and converts later Pan readings to geographic
azimuth: north 0°, east 90°, south 180°, and west 270°.

## Test without a camera

Run these commands from this directory:

```bash
python3 -m unittest discover -s tests -v
python3 ptz_poc.py calculate \
  --camera-lat 0 --camera-lon 0 \
  --reference-lat 0 --reference-lon 1 \
  --reference-pan 266 --pan-sign 1
```

These are synthetic coordinates. The reference is due east (bearing 90°), so the
result is `north_pan=176°`. Neither command contacts a camera.

## Read the camera

```bash
python3 ptz_poc.py status \
  --url http://camera.example.invalid --user admin --angle-unit tenths
```

Enter the existing camera password at the hidden prompt. For automated local
runs, `PTZ_PASSWORD` is also accepted. Never pass a password on the command line.
The tool does not save it. HTTPS validates certificates; use `--ca-file` for a
trusted private CA. HTTP is supported for the existing device. Redirects are
rejected, and environment proxies are disabled for the camera connection.

`status` returns device identity, native PTZ, converted Pan/Tilt, and advertised
native limits. Zoom remains in native units. The serial number is represented by
a SHA-256 fingerprint to detect device replacement.

The `--angle-unit` argument is mandatory. `tenths` means 3056 native units
represent 305.6°. `degrees` is available only for integer-degree AbsoluteHigh
devices; this POC rejects other XML position formats rather than guessing.

## Preview a calibration

1. Use the camera's real coordinates and choose a fixed, distant reference.
   Prefer a reference substantially farther away than the coordinate uncertainty.
   The configurable minimum distance defaults to 10 m; this is a rejection
   threshold, not a guarantee of geographic accuracy.
2. Determine the actual Pan direction: `--pan-sign 1` means Pan increases
   clockwise when viewed from above; `--pan-sign -1` means counterclockwise.
   Use a controlled movement and a known change in viewing direction to verify
   the sign. The sign cannot be inferred from a single position reading.
3. Centralize the reference horizontally in the video. Coordinate exclusive PTZ
   control with other operators and disable any competing patrol/tracking using
   the existing operating procedure. This tool does not change those settings.
4. Set the real reference coordinates in your shell, then run the preview:

```bash
read -r -p 'Reference latitude: ' REFERENCE_LAT
read -r -p 'Reference longitude: ' REFERENCE_LON

python3 ptz_poc.py calibrate \
  --url http://camera.example.invalid --angle-unit tenths \
  --camera-lat 0.0 --camera-lon 0.0 \
  --reference-lat "$REFERENCE_LAT" --reference-lon "$REFERENCE_LON" \
  --pan-sign 1 --reference-centered --exclusive-ptz
```

Use `--pan-sign 1` in this example only after verifying the clockwise convention.
The coordinates above are synthetic placeholders. Replace them with the actual
installation coordinates before contacting a real camera.

Without `--move`, `calibrate` only sends GET requests. It waits for four stable
readings, computes `reference_bearing` and `north_pan`, and displays the proposed
native target. It does not write a completed calibration or move the camera.
The operator confirmation is not computer vision verification. Every calibration
attempt reads the reference Pan again; re-center before repeating the command.

Setting a local map origin to X=0, Y=0 does not replace either geographic
coordinate pair or establish the orientation. The reference still needs known
latitude/longitude to align the local axes to true north.

## Move to north and save

After physically verifying the angle unit, direction, and usable movement limits,
repeat the calibration command with:

```text
--move --hardware-verified --output calibration.json
```

These flags are operator assertions. They do not claim that this device has
already passed physical validation. The movement endpoint is a candidate until
tested on the equipment. The tool sends one `PUT` to
`/ISAPI/PTZCtrl/channels/1/absolute` with an `AbsoluteHigh` payload. It preserves
the measured native Tilt and Zoom and validates all values against capabilities.

The tool checks that the position has not changed after reference capture. It
then polls for a stable position within the requested north tolerance (default
1°), including preserved Tilt and Zoom. HTTP success alone is insufficient.
Only a completed attempt atomically replaces `calibration.json`. A failed attempt
leaves any prior calibration file untouched. Confirm whether that prior
calibration is still physically applicable before using it again.

`--settle-timeout`, `--poll-interval`, `--http-timeout`, and `--tolerance` are
configurable. A pending HTTP request can extend the settling deadline by up to
its transport timeout. On failure, the tool exits nonzero without issuing a
second movement or restoring the old position. Check the device before retrying.

Exclusive control is coordinated by the operator. Stable readings and the last
position check reduce races but do not lock out other camera clients.

## Read normalized azimuth

```bash
python3 ptz_poc.py azimuth \
  --url http://camera.example.invalid --angle-unit tenths \
  --camera-lat 0.0 --camera-lon 0.0 \
  --calibration calibration.json
```

The result is in `[0°, 360°)`. The read checks the saved device fingerprint,
model, firmware, URL, channel, unit, and camera coordinates. Any change requires
recalibration. The saved file also contains a calibration version, timestamp,
reference coordinates, captured Pan, and calculated north Pan.

Physical relocation, a lost native origin, and origin drift after restart cannot
be detected from an ordinary status read. Check a second independent reference
after calibration and after a reboot. Recalibrate if the camera or its native
angular frame changes. Do not reboot shared equipment just to run this check
without coordinating the interruption.

## Device evidence and remaining validation

Read-only investigation on December 9, 2026 identified a DS-2DE4225IW-DE with
firmware V5.7.3, build 211229. At that time:

- `/ISAPI/PTZCtrl/channels/1/status` returned `AbsoluteHigh`: azimuth 3056,
  elevation -4, and absoluteZoom 79, using the Hikvision XML namespace.
- `/ISAPI/PTZCtrl/channels/1/capabilities` advertised native Pan 0–3600,
  Tilt -185–864, and Zoom 10–250. Read fresh capabilities on each run.
- The compass mode was manual. Compass capabilities reported
  `isSupportCalibrate=false` and `isSupportPointToNorth=false`; reading
  `/ISAPI/Compass/channels/1/calibrate` returned 403 with `notSupport`.

The status and ranges are consistent with tenths of a degree. Physical scale,
Pan direction, movement accuracy, usable limits, and native-origin stability
after reboot remain equipment validation tasks. Absolute movement and restoring
the original native pose succeeded in the later wide-view experiment.
The initial read-only investigation performed no compass writes, native-zero
changes, reboot, or live movement. A later user-authorized vision experiment
temporarily locked PTZ, opened the zoom for one street snapshot, restored the
original pose, and released the lock. See `vision-test/README.md` and its operation
records. An independently surveyed reference is required to
validate geographic accuracy; reaching the calculated Pan only validates movement.

The assisted-calibration CLI leaves video/map selection, RabbitMQ, PostgreSQL, and MCU
integration for a later stage. `geography.py` contains the reusable pure math,
`isapi.py` contains camera I/O, and `ptz_poc.py` contains orchestration and JSON
persistence. Tests use synthetic coordinates and simulated camera responses;
they never connect to the live camera. The separate `vision-test` experiment uses
locally captured images and research models; it does not write calibration.

See the vendor's [ISAPI PTZ and compass reference](https://open.hikvision.com/hardware/v2/08%E5%8D%8F%E8%AE%AE%E9%80%8F%E4%BC%A0/%E4%BA%91%E5%8F%B0%E5%92%8C%E8%B7%9F%E9%9A%8F%E5%AE%9A%E4%BD%8D.html)
for protocol capabilities. Endpoint support still depends on the actual firmware.
