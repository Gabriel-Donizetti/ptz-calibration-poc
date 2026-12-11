import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET
import io
from contextlib import redirect_stdout

from isapi import CameraError, Limits, Position

spec = importlib.util.spec_from_file_location(
    "capture_wide", Path(__file__).resolve().parents[1] / "vision-test/capture_wide.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def lock(seconds):
    return ET.fromstring(f'<LockPtz xmlns="http://www.hikvision.com/ver20/XMLSchema"><lockTime>{seconds}</lockTime></LockPtz>')


class TimedCaptureTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name)
        self.camera = Mock(channel_path="/ISAPI/PTZCtrl/channels/1")
        self.camera.url = "http://camera.test"
        self.camera.timeout = 5
        ok = ET.fromstring('<ResponseStatus><statusCode>1</statusCode></ResponseStatus>')
        self.camera.request.side_effect = [lock(0), ok, lock(44), ok, lock(0)]

    def assert_release_requested(self):
        writes = [call for call in self.camera.request.call_args_list if call.args[0] == "PUT"]
        values = [ET.fromstring(call.args[2]).findtext('{*}lockTime') for call in writes]
        self.assertEqual(values, ["45", "0"])

    def test_success_releases_and_confirms_unlock(self):
        with patch.object(module, "capture", return_value={"restored": True}) as capture:
            result = module.capture_with_timed_lock(self.camera, self.output)
        self.assertTrue(result["unlock_verified"])
        self.assertTrue(result["capture_result"]["restored"])
        capture.assert_called_once_with(self.camera, self.output, settle_timeout=12)
        self.assert_release_requested()

    def test_capture_failure_still_releases_lock(self):
        with patch.object(module, "capture", side_effect=CameraError("capture timed out")):
            with self.assertRaises(CameraError):
                module.capture_with_timed_lock(self.camera, self.output)
        self.assert_release_requested()
        record = json.loads((self.output / "lock-cycle.json").read_text())
        self.assertTrue(record["unlock_verified"])
        self.assertEqual(record["error_type"], "CameraError")

    def test_existing_lock_is_not_overridden(self):
        self.camera.request.side_effect = [lock(30)]
        with patch.object(module, "capture") as capture, self.assertRaises(CameraError):
            module.capture_with_timed_lock(self.camera, self.output)
        capture.assert_not_called()
        self.assertEqual(self.camera.request.call_count, 1)

    def test_unconfirmed_release_is_reported(self):
        ok = ET.fromstring('<ResponseStatus><statusCode>1</statusCode></ResponseStatus>')
        self.camera.request.side_effect = [lock(0), ok, lock(44), ok, lock(12)]
        with patch.object(module, "capture", return_value={"restored": True}):
            with self.assertRaisesRegex(CameraError, "unlock not confirmed"):
                module.capture_with_timed_lock(self.camera, self.output)
        record = json.loads((self.output / "lock-cycle.json").read_text())
        self.assertFalse(record["unlock_verified"])

    def test_wide_capture_preserves_pan_tilt_and_restores_zoom(self):
        original = Position(2663, 29, 141, 'http://www.hikvision.com/ver20/XMLSchema')
        target = Position(2663, 29, 10, original.namespace)
        self.camera.capabilities.return_value = Limits((0, 3600), (0, 900), (10, 250))
        self.camera.status.side_effect = [original, target, target, target]
        response = Mock()
        response.read.return_value = b'\xff\xd8test-image'
        self.camera.opener.open.return_value.__enter__ = Mock(return_value=response)
        self.camera.opener.open.return_value.__exit__ = Mock(return_value=False)
        with patch.object(module, 'wait_stable', side_effect=[original, target, original]), patch.object(module.time, 'sleep'), redirect_stdout(io.StringIO()):
            result = module.capture(self.camera, self.output)
        sent = [call.args[0] for call in self.camera.absolute.call_args_list]
        self.assertEqual(sent, [target, original])
        self.assertTrue(result['restored'])
        self.assertTrue(result['capture_saved'])

    def test_already_wide_capture_sends_no_movement(self):
        original = Position(806, 29, 10, 'http://www.hikvision.com/ver20/XMLSchema')
        self.camera.capabilities.return_value = Limits((0, 3600), (0, 900), (10, 250))
        self.camera.status.return_value = original
        response = Mock()
        response.read.return_value = b'\xff\xd8test-image'
        self.camera.opener.open.return_value.__enter__ = Mock(return_value=response)
        self.camera.opener.open.return_value.__exit__ = Mock(return_value=False)
        with patch.object(module, 'wait_stable', return_value=original), patch.object(module.time, 'sleep'), redirect_stdout(io.StringIO()):
            result = module.capture(self.camera, self.output)
        self.camera.absolute.assert_not_called()
        self.assertTrue(result['movement_not_needed'])
        self.assertTrue(result['original_pose_held'])

    def test_restore_failure_preserves_capture_and_error_record(self):
        original = Position(2663, 29, 141, 'http://www.hikvision.com/ver20/XMLSchema')
        target = Position(2663, 29, 10, original.namespace)
        self.camera.capabilities.return_value = Limits((0, 3600), (0, 900), (10, 250))
        self.camera.status.side_effect = [original, target, target, target]
        response = Mock()
        response.read.return_value = b'\xff\xd8test-image'
        self.camera.opener.open.return_value.__enter__ = Mock(return_value=response)
        self.camera.opener.open.return_value.__exit__ = Mock(return_value=False)
        with patch.object(module, 'wait_stable', side_effect=[original, target, CameraError('restore timed out')]), patch.object(module.time, 'sleep'), redirect_stdout(io.StringIO()):
            with self.assertRaises(CameraError):
                module.capture(self.camera, self.output)
        record = json.loads((self.output / 'capture-operation.json').read_text())
        self.assertTrue(record['capture_saved'])
        self.assertFalse(record['restored'])
        self.assertEqual(record['restore_error_type'], 'CameraError')
        self.assertTrue((self.output / 'wide.jpg').is_file())


if __name__ == "__main__":
    unittest.main()
