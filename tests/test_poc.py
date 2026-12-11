import argparse
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
import xml.etree.ElementTree as ET

from geography import (
    angular_error, calculate_azimuth, calculate_bearing, calculate_north_pan,
    geographic_to_pan, normalize, validate_coordinates,
)
from isapi import CameraError, ISAPI, Limits, NoRedirect, Position
from ptz_poc import calibrate, main, parser, read_azimuth, save_calibration, wait_stable


NS = "http://www.hikvision.com/ver20/XMLSchema"
POSITION = Position(2660, -4, 79, NS)
LIMITS = Limits((0, 3600), (-185, 864), (10, 250))
DEVICE = {"model": "DS-2DE4225IW-DE", "firmware": "V5.7.3", "device_fingerprint": "fixture"}
STATUS_XML = f'''<PTZStatus xmlns="{NS}" version="2.0"><AbsoluteHigh>
<azimuth>3056</azimuth><elevation>-4</elevation><absoluteZoom>79</absoluteZoom>
</AbsoluteHigh></PTZStatus>'''.encode()
CAPS_XML = f'''<PTZChanelCap xmlns="{NS}"><AbsolutePanTiltPositionSpace>
<XRange><Min>0</Min><Max>3600</Max></XRange>
<YRange><Min>-185</Min><Max>864</Max></YRange></AbsolutePanTiltPositionSpace>
<AbsoluteZoomPositionSpace><ZRange><Min>10</Min><Max>250</Max></ZRange>
</AbsoluteZoomPositionSpace></PTZChanelCap>'''.encode()
OK_XML = f'<ResponseStatus xmlns="{NS}"><statusCode>1</statusCode></ResponseStatus>'.encode()


class GeographyTests(unittest.TestCase):
    def test_cardinal_bearings(self):
        for lat, lon, expected in ((1, 0, 0), (0, 1, 90), (-1, 0, 180), (0, -1, 270)):
            with self.subTest(expected=expected):
                self.assertAlmostEqual(calculate_bearing(0, 0, lat, lon), expected)

    def test_clockwise_example(self):
        self.assertEqual(calculate_north_pan(138, 266, 1), 128)
        self.assertEqual(calculate_azimuth(128, 128, 1), 0)
        self.assertEqual(calculate_azimuth(266, 128, 1), 138)

    def test_counterclockwise_example(self):
        self.assertEqual(calculate_north_pan(90, 30, -1), 120)
        self.assertEqual(calculate_azimuth(30, 120, -1), 90)

    def test_inverse_and_full_turn_for_both_signs(self):
        for sign in (-1, 1):
            for north in (0, 0.1, 128, 359.9):
                for azimuth in (0, 1, 90, 180, 270, 359.9):
                    pan = geographic_to_pan(azimuth, north, sign)
                    self.assertAlmostEqual(angular_error(calculate_azimuth(pan, north, sign), azimuth), 0)

    def test_wraparound(self):
        self.assertEqual(angular_error(359, 1), 2)
        self.assertEqual(calculate_azimuth(1, 359, 1), 2)
        self.assertEqual(normalize(-1), 359)
        self.assertEqual(normalize(360), 0)

    def test_dateline(self):
        self.assertAlmostEqual(calculate_bearing(0, 179.9, 0, -179.9), 90)

    def test_undefined_or_close_reference(self):
        for coords in ((0, 0, 0, 0), (0, 0, 0, 0.000001), (0, 0, 0, 180), (90, 0, 80, 0)):
            with self.subTest(coords=coords), self.assertRaises(ValueError):
                calculate_bearing(*coords)

    def test_invalid_coordinates(self):
        for coords in ((91, 0), (0, 181), (float("nan"), 0), (0, float("inf")), (True, 0)):
            with self.subTest(coords=coords), self.assertRaises(ValueError):
                validate_coordinates(*coords)

    def test_invalid_angles_and_signs(self):
        for sign in (0, 2, True, 1.0):
            with self.subTest(sign=sign), self.assertRaises(ValueError):
                calculate_north_pan(90, 30, sign)
        with self.assertRaises(ValueError):
            normalize(float("nan"))
        with self.assertRaises(ValueError):
            calculate_bearing(0, 0, 1, 0, min_distance_m=0)


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.camera = ISAPI("http://camera.test", "admin", "test-only", angle_unit="tenths")
        self.camera.opener = Mock()

    def respond(self, content):
        response = Mock()
        response.status = 200
        response.read.return_value = content
        self.camera.opener.open.return_value.__enter__ = Mock(return_value=response)
        self.camera.opener.open.return_value.__exit__ = Mock(return_value=False)

    def test_observed_native_status(self):
        self.respond(STATUS_XML)
        position = self.camera.status()
        self.assertEqual(position, Position(3056, -4, 79, NS))
        self.assertAlmostEqual(self.camera.pan(position), 305.6)
        request = self.camera.opener.open.call_args.args[0]
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.full_url, "http://camera.test/ISAPI/PTZCtrl/channels/1/status")
        self.assertEqual(self.camera.opener.open.call_args.kwargs["timeout"], 5)

    def test_alternative_and_absent_namespace(self):
        for namespace in ("http://www.isapi.org/ver20/XMLSchema", ""):
            self.respond(STATUS_XML.replace(NS.encode(), namespace.encode()))
            self.assertEqual(self.camera.status().azimuth, 3056)

    def test_capabilities(self):
        self.respond(CAPS_XML)
        self.assertEqual(self.camera.capabilities(), LIMITS)

    def test_device_does_not_expose_serial(self):
        self.respond(f'<DeviceInfo xmlns="{NS}"><model>M</model><firmwareVersion>V</firmwareVersion><serialNumber>private-fixture</serialNumber></DeviceInfo>'.encode())
        device = self.camera.device()
        self.assertEqual(device["model"], "M")
        self.assertNotIn("private-fixture", json.dumps(device))
        self.assertEqual(len(device["device_fingerprint"]), 64)

    def test_absolute_payload_preserves_native_tilt_and_zoom(self):
        self.respond(OK_XML)
        target = self.camera.target(128, POSITION, LIMITS)
        self.camera.absolute(target, LIMITS)
        request = self.camera.opener.open.call_args.args[0]
        self.assertEqual(request.method, "PUT")
        self.assertTrue(request.full_url.endswith("/absolute"))
        self.assertIn(b"<PTZData ", request.data)
        self.assertNotIn(b"<ns0:", request.data)
        root = ET.fromstring(request.data)
        self.assertEqual(root.tag, f"{{{NS}}}PTZData")
        for name, value in (("azimuth", "1280"), ("elevation", "-4"), ("absoluteZoom", "79")):
            self.assertEqual(root.findtext(f"{{*}}AbsoluteHigh/{{*}}{name}"), value)

    def test_target_quantization_and_wraparound(self):
        self.assertEqual(self.camera.target(359.99, POSITION, LIMITS).azimuth, 0)
        with self.assertRaises(CameraError):
            self.camera.target(200, POSITION, replace(LIMITS, pan=(0, 1000)))
        self.camera.opener.open.assert_not_called()

    def test_http_errors_are_sanitized(self):
        for status in (401, 403, 500):
            self.camera.opener.open.side_effect = HTTPError("http://camera.test", status, "sensitive response", {}, None)
            with self.subTest(status=status), self.assertRaises(CameraError) as error:
                self.camera.status()
            self.assertNotIn("sensitive response", str(error.exception))

    def test_connection_errors_are_sanitized(self):
        for failure in (TimeoutError("private"), URLError("private")):
            self.camera.opener.open.side_effect = failure
            with self.assertRaises(CameraError) as error:
                self.camera.status()
            self.assertNotIn("private", str(error.exception))

    def test_invalid_xml_missing_position_and_wrong_scale(self):
        for content in (b"invalid", b"<PTZStatus/>", STATUS_XML.replace(b"3056", b"nan")):
            self.respond(content)
            with self.subTest(content=content), self.assertRaises(CameraError):
                self.camera.status()
        self.respond(STATUS_XML)
        self.camera.scale = 1
        with self.assertRaises(CameraError):
            self.camera.status()

    def test_200_with_device_rejection_is_not_success(self):
        self.respond(OK_XML.replace(b">1<", b">4<"))
        with self.assertRaises(CameraError):
            self.camera.absolute(POSITION, LIMITS)

    def test_200_wrong_movement_response_is_not_success(self):
        self.respond(STATUS_XML)
        with self.assertRaises(CameraError):
            self.camera.absolute(POSITION, LIMITS)

    def test_invalid_origin_and_redirect_rejected(self):
        for url in ("http://admin:secret@camera.test", "file:///tmp/a", "http://camera.test/path", "http://camera.test?x=1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                ISAPI(url, "admin", "test-only", angle_unit="tenths")
        with self.assertRaises(CameraError):
            NoRedirect().redirect_request(None, None, 302, "", {}, "http://other.test")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name) / "calibration.json"
        self.args = parser().parse_args([
            "calibrate", "--url", "http://camera.test", "--angle-unit", "tenths",
            "--camera-lat", "0", "--camera-lon", "0", "--reference-lat", "0",
            "--reference-lon", "1", "--pan-sign", "1", "--reference-centered",
            "--exclusive-ptz", "--output", str(self.output),
        ])
        self.camera = ISAPI("http://camera.test", "admin", "test-only", angle_unit="tenths")
        self.camera.device = Mock(return_value=DEVICE)
        self.camera.capabilities = Mock(return_value=LIMITS)
        self.camera.status = Mock(return_value=POSITION)
        self.camera.absolute = Mock()

    def completed(self):
        self.args.move = self.args.hardware_verified = True
        # Reference is due east (90 degrees); native Pan 266 means north Pan 176.
        target = replace(POSITION, azimuth=1760)
        with patch("ptz_poc.wait_stable", side_effect=[POSITION, target]):
            return calibrate(self.camera, self.args)

    def test_preview_never_sends_or_saves(self):
        with patch("ptz_poc.wait_stable", return_value=POSITION):
            result = calibrate(self.camera, self.args)
        self.assertEqual(result["north_pan"], 176)
        self.assertEqual(result["calibration_status"], "PREVIEW")
        self.camera.absolute.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_missing_operator_confirmation_or_hardware_validation(self):
        for field in ("exclusive_ptz", "reference_centered", "hardware_verified"):
            args = argparse.Namespace(**vars(self.args))
            args.move = True
            args.hardware_verified = True
            setattr(args, field, False)
            with self.subTest(field=field), self.assertRaises(ValueError):
                calibrate(self.camera, args)
        self.camera.device.assert_not_called()
        self.camera.absolute.assert_not_called()

    def test_invalid_reference_rejected_before_network(self):
        self.args.reference_lon = float("nan")
        with self.assertRaises(ValueError):
            calibrate(self.camera, self.args)
        self.camera.device.assert_not_called()

    def test_movement_and_completed_persistence(self):
        result = self.completed()
        target = self.camera.absolute.call_args.args[0]
        self.assertEqual(target, replace(POSITION, azimuth=1760))
        self.assertEqual(result["calibration_status"], "COMPLETED")
        self.assertEqual(result["geographic_azimuth"], 0)
        self.assertFalse(result["geographic_accuracy_verified"])
        self.assertEqual(json.loads(self.output.read_text()), result)
        self.assertNotIn("test-only", self.output.read_text())

    def test_failed_movement_preserves_valid_file(self):
        self.completed()
        original = self.output.read_bytes()
        self.camera.absolute.side_effect = CameraError("not supported")
        with patch("ptz_poc.wait_stable", return_value=POSITION), self.assertRaises(CameraError):
            calibrate(self.camera, self.args)
        self.assertEqual(self.output.read_bytes(), original)

    def test_settle_timeout_preserves_valid_file(self):
        self.completed()
        original = self.output.read_bytes()
        with patch("ptz_poc.wait_stable", side_effect=[POSITION, CameraError("timeout")]):
            with self.assertRaises(CameraError):
                calibrate(self.camera, self.args)
        self.assertEqual(self.output.read_bytes(), original)

    def test_concurrent_movement_rejected_before_put(self):
        self.args.move = self.args.hardware_verified = True
        self.camera.status.return_value = replace(POSITION, azimuth=2800)
        with patch("ptz_poc.wait_stable", return_value=POSITION), self.assertRaises(CameraError):
            calibrate(self.camera, self.args)
        self.camera.absolute.assert_not_called()

    def test_stability_requires_window_not_http_acceptance(self):
        self.camera.status.side_effect = [replace(POSITION, azimuth=x) for x in (100, 200, 300, 400, 400, 400, 400)]
        with patch("ptz_poc.time.sleep"):
            result = wait_stable(self.camera, timeout=1, interval=0.01)
        self.assertEqual(result.azimuth, 400)
        self.assertEqual(self.camera.status.call_count, 7)

    def test_target_requires_tilt_zoom_and_circular_pan(self):
        target = replace(POSITION, azimuth=0)
        self.camera.status.side_effect = [
            replace(target, zoom=80), replace(target, elevation=10),
            *[replace(target, azimuth=3599)] * 4,
        ]
        with patch("ptz_poc.time.sleep"):
            actual = wait_stable(self.camera, timeout=1, interval=0.01, target=target)
        self.assertEqual(actual.azimuth, 3599)
        self.assertEqual(self.camera.status.call_count, 6)

    def test_timeout_is_not_completion(self):
        with patch("ptz_poc.time.monotonic", side_effect=[0, 31]):
            with self.assertRaises(CameraError):
                wait_stable(self.camera, timeout=30, interval=0.5)

    def test_normalized_live_reading_from_saved_calibration(self):
        result = self.completed()
        args = argparse.Namespace(calibration=self.output, camera_lat=0, camera_lon=0)
        reading = read_azimuth(self.camera, args)
        self.assertEqual(reading["geographic_azimuth"], 90)
        self.assertEqual(reading["calibration_version"], result["calibration_version"])

    def test_changed_camera_firmware_coordinates_and_unit_rejected(self):
        self.completed()
        args = argparse.Namespace(calibration=self.output, camera_lat=0, camera_lon=0)
        original = self.output.read_text()
        for key, value in (("device_fingerprint", "changed"), ("firmware", "new"),
                           ("camera_latitude", 1), ("angle_unit", "degrees"),
                           ("calibration_status", "PREVIEW"), ("north_pan", float("nan"))):
            saved = json.loads(original)
            saved[key] = value
            self.output.write_text(json.dumps(saved))
            with self.subTest(key=key), self.assertRaises(ValueError):
                read_azimuth(self.camera, args)

    def test_incomplete_result_cannot_overwrite_saved_calibration(self):
        self.completed()
        original = self.output.read_bytes()
        with self.assertRaises(ValueError):
            save_calibration(self.output, {"calibration_status": "PREVIEW"})
        self.assertEqual(self.output.read_bytes(), original)

    def test_offline_cli_does_not_prompt_for_password(self):
        output = io.StringIO()
        with patch("ptz_poc.getpass.getpass") as prompt, redirect_stdout(output):
            result = main(["calculate", "--camera-lat", "0", "--camera-lon", "0",
                           "--reference-lat", "0", "--reference-lon", "1",
                           "--reference-pan", "266", "--pan-sign", "1"])
        prompt.assert_not_called()
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output.getvalue())["north_pan"], 176)

    def test_cli_error_returns_nonzero(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["calculate", "--camera-lat", "0", "--camera-lon", "0",
                                   "--reference-lat", "0", "--reference-lon", "0",
                                   "--reference-pan", "266", "--pan-sign", "1"]), 1)


if __name__ == "__main__":
    unittest.main()
