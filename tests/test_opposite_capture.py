import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from isapi import CameraError, ISAPI, Limits, Position
from north_analysis import load_config, load_frames
from north_capture import capture_opposite


ROOT = Path(__file__).resolve().parents[1]


class Camera:
    def __init__(self, *, unit="tenths", pan=2663):
        self.angle_unit = unit
        self.scale = .1 if unit == "tenths" else 1
        self.original = self.current = Position(pan, 29, 10, "camera-namespace")
        self.limits = Limits((0, round(360 / self.scale)), (-50, 900), (10, 250))
        self.moves = []
        self.fail_restore = False
        self.command_timeout = False

    def status(self):
        return self.current

    def pan(self, pose):
        return pose.azimuth * self.scale % 360

    def capabilities(self):
        return self.limits

    def target(self, pan, original, limits):
        return ISAPI.target(self, pan, original, limits)

    def absolute(self, pose, limits):
        limits.validate(pose)
        self.moves.append(pose)
        if self.fail_restore and pose == self.original:
            raise CameraError("Restore failed")
        self.current = pose
        if self.command_timeout and pose != self.original:
            raise CameraError("Command response timed out after movement")


class OppositeCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "capture"
        self.camera = Camera()
        self.config = load_config(ROOT / "experiments/example.json")
        self.snapshot_calls = 0
        self.snapshot_action = None
        def snapshot():
            self.snapshot_calls += 1
            if self.snapshot_action:
                self.snapshot_action(self.snapshot_calls)
            return b"\xff\xd8test-image"
        self.snapshot = snapshot
        self.wait = patch("north_capture.wait_stable", side_effect=lambda camera, **kwargs: camera.status())
        self.wait.start()
        self.addCleanup(self.wait.stop)

    def capture(self, **kwargs):
        return capture_opposite(self.camera, self.snapshot, self.config, self.output,
                                exclusive_ptz=True, sleep=lambda seconds: None, **kwargs)

    def operation(self):
        return json.loads((self.output / "capture-operation.json").read_text())

    def test_half_turn_wraparound_preserves_tilt_zoom_and_restores(self):
        result = self.capture()
        self.assertEqual([pose.azimuth for pose in self.camera.moves], [863, 2663])
        self.assertTrue(all(pose.elevation == 29 and pose.zoom == 10 for pose in self.camera.moves))
        self.assertTrue(result["restored"])
        self.assertTrue(result["complete"])
        generated = load_config(self.output / "experiment.json")
        frames = load_frames(generated)
        self.assertEqual(len(frames), 2)
        self.assertTrue(all(frame["eligible"] for frame in frames))
        self.assertAlmostEqual((frames[1]["pan_degrees"] - frames[0]["pan_degrees"]) % 360, 180)

    def test_explicit_degree_unit(self):
        self.camera = Camera(unit="degrees", pan=315)
        self.config["camera"]["angle_unit"] = "degrees"
        self.capture()
        self.assertEqual([pose.azimuth for pose in self.camera.moves], [135, 315])

    def test_missing_exclusive_control_rejected_before_io(self):
        with self.assertRaises(ValueError):
            capture_opposite(self.camera, self.snapshot, self.config, self.output)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.camera.moves, [])

    def test_hardware_limits_reject_opposite_before_movement(self):
        self.camera.original = self.camera.current = Position(100, 29, 10, "camera-namespace")
        self.camera.limits = Limits((0, 900), (-50, 900), (10, 250))
        with self.assertRaises(CameraError):
            self.capture()
        self.assertEqual(self.camera.moves, [])
        self.assertEqual(self.snapshot_calls, 0)

    def test_second_snapshot_failure_still_restores_original(self):
        def fail_second(count):
            if count == 2:
                raise CameraError("JPEG unavailable")
        self.snapshot_action = fail_second
        with self.assertRaises(CameraError):
            self.capture()
        self.assertEqual(self.camera.current, self.camera.original)
        self.assertTrue(self.operation()["restored"])
        self.assertFalse(self.operation()["complete"])
        self.assertEqual(len(json.loads((self.output / "manifest.json").read_text())), 1)

    def test_concurrent_controller_rejects_image_and_avoids_more_commands(self):
        def change_position(count):
            if count == 2:
                self.camera.current = Position(1500, 40, 80, "camera-namespace")
        self.snapshot_action = change_position
        with self.assertRaises(CameraError):
            self.capture()
        self.assertEqual(len(self.camera.moves), 1)
        self.assertTrue(self.operation()["manual_recovery_required"])
        self.assertFalse(self.operation()["restored"])
        self.assertFalse((self.output / "direction-b.jpg").exists())

    def test_restore_failure_is_failure_even_with_two_saved_images(self):
        self.camera.fail_restore = True
        with self.assertRaises(CameraError):
            self.capture()
        record = self.operation()
        self.assertFalse(record["complete"])
        self.assertFalse(record["restored"])
        self.assertTrue(record["manual_recovery_required"])
        self.assertEqual(record["restore_error_type"], "CameraError")
        self.assertTrue((self.output / "direction-b.jpg").exists())

    def test_command_timeout_after_accepted_move_still_restores(self):
        self.camera.command_timeout = True
        with self.assertRaises(CameraError):
            self.capture()
        self.assertEqual(self.camera.current, self.camera.original)
        self.assertTrue(self.operation()["restored"])
        self.assertFalse(self.operation()["complete"])

    def test_keyboard_interrupt_still_restores(self):
        def interrupt(count):
            if count == 2:
                raise KeyboardInterrupt()
        self.snapshot_action = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.capture()
        self.assertEqual(self.camera.current, self.camera.original)
        self.assertTrue(self.operation()["restored"])
        self.assertEqual(self.operation()["error_type"], "KeyboardInterrupt")

    def test_existing_directory_is_not_overwritten(self):
        self.output.mkdir()
        with self.assertRaises(FileExistsError):
            self.capture()
        self.assertEqual(self.camera.moves, [])

    def test_cli_against_local_http_camera_restores_and_only_writes_absolute(self):
        state = {"azimuth": 2663, "elevation": 29, "absoluteZoom": 10}
        calls, moves = [], []
        class Handler(BaseHTTPRequestHandler):
            def log_message(inner, *args):
                pass

            def send_body(inner, body, content_type="application/xml"):
                inner.send_response(200)
                inner.send_header("Content-Type", content_type)
                inner.send_header("Content-Length", str(len(body)))
                inner.end_headers()
                inner.wfile.write(body)

            def do_GET(inner):
                calls.append(("GET", inner.path))
                if inner.path.endswith("/capabilities"):
                    body = b'''<PTZChannelCap>
                      <AbsolutePanTiltPositionSpace>
                        <XRange><Min>0</Min><Max>3600</Max></XRange>
                        <YRange><Min>-50</Min><Max>900</Max></YRange>
                      </AbsolutePanTiltPositionSpace>
                      <AbsoluteZoomPositionSpace><ZRange><Min>10</Min><Max>250</Max></ZRange></AbsoluteZoomPositionSpace>
                    </PTZChannelCap>'''
                    inner.send_body(body)
                elif inner.path.endswith("/status"):
                    fields = "".join(f"<{key}>{value}</{key}>" for key, value in state.items())
                    inner.send_body(f"<PTZStatus><AbsoluteHigh>{fields}</AbsoluteHigh></PTZStatus>".encode())
                elif inner.path == "/ISAPI/Streaming/channels/101/picture":
                    inner.send_body(b"\xff\xd8simulated-jpeg", "image/jpeg")
                else:
                    inner.send_error(404)

            def do_PUT(inner):
                calls.append(("PUT", inner.path))
                if inner.path != "/ISAPI/PTZCtrl/channels/1/absolute":
                    inner.send_error(405)
                    return
                root = ET.fromstring(inner.rfile.read(int(inner.headers["Content-Length"])))
                for key in state:
                    state[key] = int(root.findtext("{*}AbsoluteHigh/{*}" + key))
                moves.append(dict(state))
                inner.send_body(b"<ResponseStatus><statusCode>1</statusCode></ResponseStatus>")
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            self.config["camera"]["url"] = f"http://127.0.0.1:{server.server_port}"
            self.config["camera"]["id"] = "simulated-http-camera"
            path = Path(self.temp.name) / "http-config.json"
            path.write_text(json.dumps(self.config))
            environment = dict(os.environ, PTZ_PASSWORD="synthetic-test-value")
            result = subprocess.run([sys.executable, str(ROOT / "north_experiment.py"),
                "capture-opposite", "--config", str(path), "--output", str(self.output),
                "--exclusive-ptz"], capture_output=True, text=True, env=environment, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(self.operation()["complete"])
            self.assertTrue(self.operation()["restored"])
            self.assertEqual([move["azimuth"] for move in moves], [863, 2663])
            self.assertEqual(state, {"azimuth": 2663, "elevation": 29, "absoluteZoom": 10})
            writes = [path for method, path in calls if method != "GET"]
            self.assertEqual(writes, ["/ISAPI/PTZCtrl/channels/1/absolute"] * 2)
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
