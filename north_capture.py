"""Capture the current view and its opposite, then verify restoration."""

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from geography import angular_error
from isapi import CameraError
from north_analysis import sha256_file, write_json
from ptz_poc import wait_stable


def capture_opposite(camera, snapshot, config, output, *, exclusive_ptz=False,
                     sleep=time.sleep, settle_timeout=12):
    if not exclusive_ptz:
        raise ValueError("Pause external patrol/controllers and confirm --exclusive-ptz first")
    if camera.angle_unit != config["camera"]["angle_unit"]:
        raise ValueError("Camera adapter and experiment angle units differ")
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    record = {"schema_version": 1, "started_at_utc": datetime.now(timezone.utc).isoformat(),
              "protocol": "current Pan, then Pan + 180 degrees; preserve Tilt and Zoom",
              "capture_code_sha256": sha256_file(__file__),
              "exclusive_ptz_declared_by_operator": True,
              "movement_attempted": False, "restore_attempted": False,
              "restored": False, "complete": False,
              "persistent_configuration_writes": 0}
    manifest = []
    new_config = json.loads(json.dumps(config))
    new_config["inputs"] = [{"id": "opposite", "manifest": str(output / "manifest.json")}]
    new_config["input_origin"] = "controlled_opposite_pair"
    write_json(output / "experiment.json", new_config)

    def persist():
        write_json(output / "capture-operation.json", record)
        write_json(output / "manifest.json", manifest)

    def near(actual, expected):
        return (angular_error(camera.pan(actual), camera.pan(expected)) <= camera.scale * 2 + 1e-8
                and abs(actual.elevation - expected.elevation) <= 1
                and actual.zoom == expected.zoom)

    def stable(target=None):
        return wait_stable(camera, timeout=settle_timeout, interval=0.4,
                           target=target, tolerance=camera.scale * 2)

    def save_frame(expected, name):
        sleep(1)  # Allow optics/video to settle; telemetry alone cannot prove JPEG synchronization.
        before = camera.status()
        if not near(before, expected):
            raise CameraError("PTZ target no longer held; another controller may be active")
        image = snapshot()
        after = camera.status()
        if before != after:
            raise CameraError("Position changed during snapshot; image rejected")
        if not image.startswith(b"\xff\xd8"):
            raise CameraError("Snapshot did not return JPEG")
        (output / name).write_bytes(image)
        manifest.append({"file": name, "native_position": {
            "azimuth": after.azimuth, "elevation": after.elevation, "absoluteZoom": after.zoom},
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "matching_position_before_and_after_capture": True,
            "position_before": asdict(before), "position_after": asdict(after),
            "capture_code_sha256": record["capture_code_sha256"],
            "selection": "predeclared current/opposite pair; no image-content selection"})
        persist()
        return after

    original = target = None
    failure = None
    persist()
    try:
        limits = camera.capabilities()
        original = stable()
        limits.validate(original)
        target = camera.target((camera.pan(original) + 180) % 360, original, limits)
        # Validate both targets before the first movement. Hardware limits may prohibit half a turn.
        record["original_native_position"] = asdict(original)
        record["opposite_native_position"] = asdict(target)
        persist()
        first = save_frame(original, "direction-a.jpg")
        if camera.status() != first:
            raise CameraError("PTZ changed before the opposite command; no movement sent")
        record["movement_attempted"] = True
        persist()
        camera.absolute(target, limits)
        actual = stable(target)
        save_frame(actual, "direction-b.jpg")
    except BaseException as error:
        # Include Ctrl+C: restoration is still attempted while the operation owns its target.
        record["error_type"] = type(error).__name__
        failure = error
    finally:
        try:
            if original is not None:
                current = camera.status()
                record["position_before_restore"] = asdict(current)
                if near(current, original):
                    record["restored"] = True
                    record["restore_not_needed"] = True
                    record["restored_native_position"] = asdict(current)
                elif record["movement_attempted"] and target is not None and near(current, target):
                    record["restore_attempted"] = True
                    persist()
                    camera.absolute(original, limits)
                    restored = stable(original)
                    record["restored"] = near(restored, original)
                    record["restored_native_position"] = asdict(restored)
                else:
                    record["restore_skipped"] = "Position is outside owned targets; possible concurrent PTZ control"
                if not record["restored"]:
                    record["manual_recovery_required"] = True
                    if failure is None:
                        failure = CameraError("Original pose not restored; inspect capture-operation.json before moving again")
        except Exception as error:
            record["restore_error_type"] = type(error).__name__
            record["manual_recovery_required"] = True
            if failure is None:
                failure = error
        finally:
            record["complete"] = failure is None and len(manifest) == 2 and record["restored"]
            record["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
            persist()
    if failure is not None:
        raise failure
    return record
