"""CLI proof of concept: calculate, read, preview calibration, move, and normalize."""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid

from geography import (
    angular_error, calculate_azimuth, calculate_bearing, calculate_north_pan,
    finite, validate_coordinates, validate_sign,
)
from isapi import CameraError, ISAPI, Position


def wait_stable(camera: ISAPI, *, timeout: float, interval: float,
                target: Position | None = None, tolerance: float = 1,
                samples: int = 4) -> Position:
    """Require a stable window, including Tilt and Zoom, rather than only HTTP 200."""
    deadline = time.monotonic() + timeout
    window: list[Position] = []
    while time.monotonic() < deadline:
        current = camera.status()
        anchor = window[0] if window else current
        steady = (angular_error(camera.pan(current), camera.pan(anchor)) <= camera.scale
                  and abs(current.elevation - anchor.elevation) <= 1
                  and current.zoom == anchor.zoom)
        reached = (target is None or (
            angular_error(camera.pan(current), camera.pan(target)) <= tolerance
            and abs(current.elevation - target.elevation) <= 1
            and current.zoom == target.zoom))
        window = (window + [current]) if steady and reached else ([current] if reached else [])
        if len(window) >= samples:
            return current
        time.sleep(min(interval, max(0, deadline - time.monotonic())))
    raise CameraError("PTZ did not stabilize at the requested position before timeout")


def save_calibration(path: Path, calibration: dict) -> None:
    """Replace only a completed calibration, atomically; no credentials are saved."""
    if calibration.get("calibration_status") != "COMPLETED":
        raise ValueError("Only completed calibrations may be persisted")
    contents = json.dumps(calibration, indent=2, allow_nan=False) + "\n"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".ptz-", delete=False) as output:
            temporary = output.name
            output.write(contents)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def calibration_result(args, reference_pan: float) -> dict:
    bearing = calculate_bearing(args.camera_lat, args.camera_lon, args.reference_lat,
                                args.reference_lon, min_distance_m=args.min_distance)
    return {
        "camera_latitude": args.camera_lat, "camera_longitude": args.camera_lon,
        "reference_latitude": args.reference_lat, "reference_longitude": args.reference_lon,
        "reference_bearing": bearing, "reference_pan": reference_pan,
        "north_pan": calculate_north_pan(bearing, reference_pan, args.pan_sign),
        "pan_sign": args.pan_sign,
    }


def calibrate(camera: ISAPI, args) -> dict:
    # Validate geographic input and movement prerequisites before any I/O.
    calibration_result(args, 0)
    if not args.reference_centered or not args.exclusive_ptz:
        raise ValueError("Center the reference and confirm exclusive PTZ control first")
    if args.move and not args.hardware_verified:
        raise ValueError("Verify angle unit, Pan direction, and movement limits before --move")
    device = camera.device()
    limits = camera.capabilities()
    reference = wait_stable(camera, timeout=args.settle_timeout, interval=args.poll_interval)
    limits.validate(reference)
    result = calibration_result(args, camera.pan(reference))
    target = camera.target(result["north_pan"], reference, limits)
    if args.tolerance < angular_error(camera.pan(target), result["north_pan"]):
        raise ValueError("Tolerance is smaller than native position quantization error")
    result.update({
        "schema_version": 1, "calibration_version": str(uuid.uuid4()),
        "camera_url": camera.url, "channel": camera.channel, **device,
        "angle_unit": camera.angle_unit,
        "calibration_status": "PREVIEW", "target_native": asdict(target),
        "movement_sent": False,
    })
    if not args.move:
        return result
    # Narrow the confirmation/read/movement race; external clients still require coordination.
    before_move = camera.status()
    if (angular_error(camera.pan(before_move), camera.pan(reference)) > camera.scale
            or abs(before_move.elevation - reference.elevation) > 1
            or before_move.zoom != reference.zoom):
        raise CameraError("PTZ changed after reference capture; center the reference again")
    camera.absolute(target, limits)
    actual = wait_stable(camera, timeout=args.settle_timeout, interval=args.poll_interval,
                         target=target, tolerance=args.tolerance)
    error = angular_error(camera.pan(actual), result["north_pan"])
    if error > args.tolerance:
        raise CameraError("Movement settled outside the calculated north tolerance")
    result.update({
        "calibration_status": "COMPLETED", "movement_sent": True,
        "calibrated_at": datetime.now(timezone.utc).isoformat(),
        "current_pan": camera.pan(actual), "angular_error": error,
        "geographic_azimuth": calculate_azimuth(camera.pan(actual), result["north_pan"], args.pan_sign),
        "tolerance_degrees": args.tolerance,
        "geographic_accuracy_verified": False,
    })
    save_calibration(args.output, result)
    return result


def read_azimuth(camera: ISAPI, args) -> dict:
    calibration = json.loads(args.calibration.read_text(encoding="utf-8"))
    if (calibration.get("schema_version") != 1
            or calibration.get("calibration_status") != "COMPLETED"):
        raise ValueError("Calibration is incomplete or has an unsupported schema")
    validate_coordinates(args.camera_lat, args.camera_lon)
    validate_sign(calibration["pan_sign"])
    if not 0 <= finite(calibration["north_pan"], "north_pan") < 360:
        raise ValueError("Invalid north_pan in calibration")
    expected = {"camera_url": camera.url, "channel": camera.channel,
                "angle_unit": camera.angle_unit, **camera.device(),
                "camera_latitude": args.camera_lat, "camera_longitude": args.camera_lon}
    if any(calibration.get(key) != value for key, value in expected.items()):
        raise ValueError("Camera identity, firmware, coordinates, or unit changed; recalibrate")
    position = camera.status()
    return {
        "current_pan": camera.pan(position),
        "geographic_azimuth": calculate_azimuth(camera.pan(position), calibration["north_pan"],
                                                 calibration["pan_sign"]),
        "calibration_version": calibration["calibration_version"],
        "observed_at": datetime.now(timezone.utc).isoformat(),
    }


def positive(value: str) -> float:
    number = finite(float(value), "argument")
    if number <= 0:
        raise argparse.ArgumentTypeError("Value must be positive")
    return number


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    def coordinates(command):
        command.add_argument("--camera-lat", type=float, required=True)
        command.add_argument("--camera-lon", type=float, required=True)
    def reference(command):
        coordinates(command)
        command.add_argument("--reference-lat", type=float, required=True)
        command.add_argument("--reference-lon", type=float, required=True)
        command.add_argument("--pan-sign", type=int, choices=(-1, 1), required=True)
        command.add_argument("--min-distance", type=positive, default=10,
                             help="Minimum reference distance in meters (default: 10)")
    def connection(command):
        command.add_argument("--url", required=True, help="Camera HTTP(S) origin")
        command.add_argument("--user", default="admin")
        command.add_argument("--channel", type=int, default=1)
        command.add_argument("--angle-unit", choices=("tenths", "degrees"), required=True)
        command.add_argument("--http-timeout", type=positive, default=5)
        command.add_argument("--ca-file", help="Trusted CA file for camera HTTPS")
    offline = commands.add_parser("calculate", help="Offline calculation; never contacts the camera")
    reference(offline)
    offline.add_argument("--reference-pan", type=float, required=True, help="Pan in degrees")
    status = commands.add_parser("status", help="Read device, native PTZ, and limits")
    connection(status)
    calibration = commands.add_parser("calibrate", help="Preview by default; optional physical movement")
    connection(calibration)
    reference(calibration)
    calibration.add_argument("--reference-centered", action="store_true")
    calibration.add_argument("--exclusive-ptz", action="store_true",
                             help="Operator has coordinated exclusive PTZ control")
    calibration.add_argument("--move", action="store_true", help="Send physical absolute movement")
    calibration.add_argument("--hardware-verified", action="store_true",
                             help="Operator verified angle unit, direction, and movement limits")
    calibration.add_argument("--tolerance", type=positive, default=1, help="Degrees; default: 1")
    calibration.add_argument("--settle-timeout", type=positive, default=30)
    calibration.add_argument("--poll-interval", type=positive, default=0.5)
    calibration.add_argument("--output", type=Path, default=Path("calibration.json"))
    azimuth = commands.add_parser("azimuth", help="Read current position with saved logical north")
    connection(azimuth)
    coordinates(azimuth)
    azimuth.add_argument("--calibration", type=Path, default=Path("calibration.json"))
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "calculate":
            result = calibration_result(args, finite(args.reference_pan, "reference_pan"))
        else:
            # Password is never a CLI argument or part of persisted calibration data.
            password = os.environ.get("PTZ_PASSWORD")
            if password is None:
                password = getpass.getpass("Camera password: ")
            camera = ISAPI(args.url, args.user, password, angle_unit=args.angle_unit,
                           channel=args.channel, timeout=args.http_timeout, ca_file=args.ca_file)
            if args.command == "status":
                device, limits, position = camera.device(), camera.capabilities(), camera.status()
                limits.validate(position)
                result = {**device, "native_position": asdict(position),
                          "angle_unit": camera.angle_unit, "pan_degrees": camera.pan(position),
                          "tilt_degrees": position.elevation * camera.scale,
                          "native_limits": asdict(limits)}
            elif args.command == "calibrate":
                result = calibrate(camera, args)
            else:
                result = read_azimuth(camera, args)
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0
    except (CameraError, ValueError, OSError, KeyError, TypeError):
        # Specific domain/network errors contain no response body or credentials.
        error = sys.exc_info()[1]
        message = str(error) if isinstance(error, (CameraError, ValueError)) else "Invalid calibration file or local I/O failure"
        print(f"Error: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
