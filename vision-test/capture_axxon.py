"""Temporarily acquire one Axxon PTZ session, capture, restore, and release."""

import json
from pathlib import Path
import threading
import time

import requests
from requests.auth import HTTPBasicAuth

from capture_wide import capture


def capture_via_axxon(camera, output: Path, *, axxon_url: str, username: str,
                      password: str, telemetry_id: str, pan_native=None,
                      tilt_native=None):
    output.mkdir(exist_ok=True, parents=True)
    http = requests.Session()
    http.trust_env = False
    http.auth = HTTPBasicAuth(username, password)
    session_id = None
    worker = None
    stop = threading.Event()
    record = {"session_acquired": False, "session_released": False,
              "persistent_preset_or_schedule_writes": 0, "keepalive_count": 0,
              "session_priority": 1}

    def persist():
        (output / "axxon-session-operation.json").write_text(json.dumps(record, indent=2))

    def call(action, parameters):
        try:
            response = http.get(
                axxon_url.rstrip("/") + "/control/telemetry/session/" + action + "/" + telemetry_id,
                params=parameters, timeout=(4, 5), allow_redirects=False,
            )
        except requests.RequestException:
            raise RuntimeError("Axxon session connection failed") from None
        if not response.ok:
            raise RuntimeError(f"Axxon session HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError:
            data = {}
        if isinstance(data, dict) and data.get("error_code"):
            raise RuntimeError(f"Axxon session error {data['error_code']}")
        return data

    def maintain():
        # The publisher requires keepalive at least every ten seconds. Stop after
        # one minute even if the caller stalls, allowing the session to expire.
        deadline = time.monotonic() + 60
        while not stop.wait(3) and time.monotonic() < deadline:
            try:
                call("keepalive", {"session_id": session_id})
                record["keepalive_count"] += 1
            except Exception:
                record["keepalive_failed"] = True
                break

    try:
        acquired = call("acquire", {"session_priority": 1})
        session_id = acquired.get("session_id") if isinstance(acquired, dict) else None
        if session_id is None:
            raise RuntimeError("Axxon did not grant the requested PTZ session")
        record["session_acquired"] = True
        persist()
        worker = threading.Thread(target=maintain, daemon=True)
        worker.start()
        record["capture_result"] = capture(camera, output, pan_native=pan_native,
                                            tilt_native=tilt_native, settle_timeout=12)
    except Exception as error:
        record["error_type"] = type(error).__name__
        raise
    finally:
        stop.set()
        if worker:
            worker.join(timeout=6)
        try:
            if session_id is not None:
                call("release", {"session_id": session_id})
                record["session_released"] = True
        finally:
            persist()
            http.close()
    return record
