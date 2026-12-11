"""Capture one authorized wide view, then restore the measured native PTZ pose."""

from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
import json
import sys
import time
from urllib.request import Request
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from isapi import CameraError, Position
from ptz_poc import wait_stable


def capture(camera, output: Path, *, pan_native=None, tilt_native=None, settle_timeout=20):
    output.mkdir(parents=True, exist_ok=True)
    limits = camera.capabilities()
    original = wait_stable(camera, timeout=settle_timeout, interval=0.4)
    limits.validate(original)
    target = Position(original.azimuth if pan_native is None else pan_native,
                      original.elevation if tilt_native is None else tilt_native,
                      limits.zoom[0], original.namespace)
    limits.validate(target)
    record = {
        "original_native_position": asdict(original),
        "target_native_position": asdict(target),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "movement_attempted": False, "movement_accepted": False,
        "capture_saved": False, "restored": False,
    }
    def save():
        (output / "capture-operation.json").write_text(json.dumps(record, indent=2))
    save()
    if camera.status() != original:
        raise CameraError("Position changed before capture; no movement sent")
    print("Original:", original, "Target:", target, flush=True)
    try:
        if target != original:
            record["movement_attempted"] = True
            save()
            camera.absolute(target, limits)
            record["movement_accepted"] = True
            save()
            actual = wait_stable(camera, timeout=settle_timeout, interval=0.4,
                                 target=target, tolerance=0.2)
        else:
            record["movement_not_needed"] = True
            actual = original
        # Let optical focus settle, then bracket the JPEG with fresh PTZ readings.
        time.sleep(1)
        before = camera.status()
        if before != actual:
            raise CameraError("Position changed while preparing capture")
        request = Request(camera.url + "/ISAPI/Streaming/channels/101/picture")
        with camera.opener.open(request, timeout=camera.timeout) as response:
            image = response.read(10 * 1024 * 1024)
        after = camera.status()
        if before != after or not image.startswith(b"\xff\xd8"):
            raise CameraError("Capture was unstable or did not return JPEG")
        (output / "wide.jpg").write_bytes(image)
        manifest = [{
            "file": "wide.jpg", "native_position": {
                "azimuth": after.azimuth, "elevation": after.elevation,
                "absoluteZoom": after.zoom,
            },
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "matching_position_before_and_after_capture": True,
        }]
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2))
        record["capture_saved"] = True
        save()
        print("Wide capture saved", len(image), flush=True)
    finally:
        # Restore only while the device is still holding this operation's target.
        # Do not compete with another operator or an automatically resumed action.
        try:
            current = camera.status()
            record["position_before_restore"] = asdict(current)
            target_held = (
                abs(current.azimuth - target.azimuth) <= 2
                and abs(current.elevation - target.elevation) <= 1
                and current.zoom == target.zoom
            )
            if current == original:
                record["original_pose_held"] = True
                record["restore_not_needed"] = True
                print("Original position already held", flush=True)
            elif target_held:
                camera.absolute(original, limits)
                restored = wait_stable(camera, timeout=settle_timeout, interval=0.4,
                                       target=original, tolerance=0.2)
                record["restored"] = True
                record["restored_native_position"] = asdict(restored)
                print("Original position restored:", restored, flush=True)
            else:
                record["restore_skipped"] = "Target not held; rejected command or concurrent PTZ control"
                print("Restore skipped: target no longer held", flush=True)
        except Exception as error:
            record["restore_error_type"] = type(error).__name__
            raise
        finally:
            save()
    return record


def capture_with_timed_lock(camera, output: Path, *, pan_native=None, tilt_native=None):
    """Use the 45-second lease verified on this device; always release it."""
    output.mkdir(parents=True, exist_ok=True)
    endpoint = camera.channel_path + "/lockPTZ"
    document = camera.request("GET", endpoint)
    node = document.find("{*}lockTime")
    if node is None or node.text != "0":
        raise CameraError("Existing or unknown PTZ lock; no settings changed")
    if document.tag.startswith("{"):
        ET.register_namespace("", document.tag[1:].split("}")[0])
    record = {"original_lock_seconds": 0, "requested_lock_seconds": 45,
              "lock_accepted": False, "unlock_verified": False}
    def persist():
        (output / "lock-cycle.json").write_text(json.dumps(record, indent=2))
    def set_time(value):
        node.text = str(value)
        return camera.request("PUT", endpoint,
                              ET.tostring(document, encoding="utf-8", xml_declaration=True))
    try:
        set_time(45)
        record["lock_accepted"] = True
        state = camera.request("GET", endpoint)
        record["lock_after_request"] = state.findtext("{*}lockTime")
        if int(record["lock_after_request"] or 0) <= 0:
            raise CameraError("Temporary PTZ lock was not confirmed")
        persist()
        options = {"settle_timeout": 12}
        if pan_native is not None:
            options["pan_native"] = pan_native
        if tilt_native is not None:
            options["tilt_native"] = tilt_native
        record["capture_result"] = capture(camera, output, **options)
    except Exception as error:
        record["error_type"] = type(error).__name__
        raise
    finally:
        try:
            set_time(0)
            state = camera.request("GET", endpoint)
            record["lock_after_release"] = state.findtext("{*}lockTime")
            record["unlock_verified"] = record["lock_after_release"] == "0"
            if not record["unlock_verified"]:
                raise CameraError("PTZ unlock not confirmed; check the device")
        finally:
            persist()
    return record


if __name__ == "__main__":
    import argparse
    import getpass
    import os
    from isapi import ISAPI
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--move-and-restore", action="store_true", required=True)
    args = parser.parse_args()
    password = os.environ.get("PTZ_PASSWORD")
    if password is None:
        password = getpass.getpass("Camera password: ")
    camera = ISAPI(args.url, args.user, password, angle_unit="tenths")
    print(json.dumps(capture_with_timed_lock(camera, args.output), indent=2))
