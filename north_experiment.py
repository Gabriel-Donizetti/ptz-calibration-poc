"""Offline north experiments, read-only sampling and explicit opposite-view capture."""

import argparse
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import sys
import time
from urllib.request import Request

from geography import angular_error
from isapi import CameraError, ISAPI
from north_analysis import (canonical_hash, compare_reference, evaluate, load_config,
                            load_frames, sha256_file, write_json)
from north_backend import OrienterBackend, offline_network
from north_capture import capture_opposite

ROOT = Path(__file__).resolve().parent


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def log(message):
    print(message, flush=True)


def semantic_predictions(raw):
    """Numeric replay target; execution times are intentionally excluded."""
    return [{"id": frame["id"], "image_sha256": frame["image_sha256"],
             "native_position": frame["native_position"], "eligible": frame["eligible"],
             "profiles": frame.get("profiles", []),
             "skipped_profiles": frame.get("skipped_profiles", [])}
            for frame in raw["frames"]]


def render_report(report, path):
    # Plain Markdown contains links to local evidence; it is never a calibration file.
    result = report["evaluation"]
    lines = ["# Experimento de norte geográfico", "", f"Resultado: **{result['status']}**", "",
             "Este resultado não confirma o norte geográfico e não foi aplicado à câmera.", "",
             f"Câmera: `{report['camera_id']}`", "",
             f"SHA-256 das previsões: `{report['predictions_sha256']}`", "",
             f"Direções distintas aceitas: {len(result['distinct_pan_views'])}", "",
             "Motivos: " + (", ".join(result["reasons"]) or "consistência interna aprovada"), "",
             "| Imagem | Perfil | Sigma GPS (m) | Azimute estimado (°) | Pan do norte (°) | Massa ±15° |",
             "|---|---|---:|---:|---:|---:|"]
    for row in result["all_north_estimates"]:
        lines.append(f"| {row['frame_id']} | {row['profile_id']} | {row['gps_sigma_meters']} | "
                     f"{row['heading_degrees']:.4f} | {row['north_pan_degrees']:.4f} | "
                     f"{row['mass_within_15_degrees']:.4f} |")
    if result["opposite_view_checks"]:
        lines += ["", "## Comparação das vistas opostas", "",
                  "| Frames | Perfil | Sigma GPS (m) | Mudança de azimute estimada (°) | Erro da mudança (°) | Coerente |",
                  "|---|---|---:|---:|---:|---|"]
        for row in result["opposite_view_checks"]:
            lines.append(f"| {row['first_frame_id']} → {row['second_frame_id']} | {row['profile_id']} | "
                         f"{row['gps_sigma_meters']} | {row['estimated_heading_change_degrees']:.4f} | "
                         f"{row['heading_change_error_degrees']:.4f} | {row['within_tolerance']} |")
    lines += ["", "## Exclusões", ""]
    for frame in report["frames"]:
        if not frame["eligible"]:
            lines.append(f"- {frame['id']}: {', '.join(frame['exclusion_reasons'])}")
        for skip in frame.get("skipped_profiles", []):
            lines.append(f"- {frame['id']}, {skip['profile_id']}: {skip['reason']}")
    if report["input_origin"] == "historical_manual":
        lines += ["", "As imagens históricas tiveram enquadramento escolhido manualmente. Os novos perfis são",
                  "fixados antes da execução, mas isso não transforma dados históricos em um teste cego."]
    lines += ["", "Os limiares de avaliação são heurísticos; massa do modelo não é probabilidade de acerto medida.",
              "Pan crescente no sentido horário é uma hipótese declarada nos exemplos, ainda não medida.",
              "", "Detalhes, parâmetros, versões e hashes estão em `report.json` e `raw-predictions.json`.", ""]
    Path(path).write_text("\n".join(lines), encoding="utf-8")


def run_experiment(config_path, output, reference_path=None, backend_factory=OrienterBackend):
    config = load_config(config_path)
    frames = load_frames(config)
    if not frames:
        raise ValueError("Manifest sem capturas. Cadastre imagens locais ou use collect/capture-opposite; o exemplo publicado não contém fotos reais.")
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "effective-config.json", config)
    provenance = {"started_at_utc": utc_now(), "map_sha256": sha256_file(config["map_file"]),
                  "input_config_sha256": sha256_file(config_path),
                  "effective_config_sha256": canonical_hash(config),
                  "code_sha256": {name: sha256_file(ROOT / name) for name in
                                  ("north_analysis.py", "north_backend.py", "north_experiment.py",
                                   "geography.py", "isapi.py", "north_capture.py", "ptz_poc.py")}}
    try:
        with offline_network():
            backend = backend_factory(config)
            provenance["model"] = backend.provenance
            for frame in frames:
                frame["profiles"], frame["skipped_profiles"] = [], []
                if not frame["eligible"]:
                    log(f"Excluída: {frame['id']} ({', '.join(frame['exclusion_reasons'])})")
                    continue
                log(f"Inferência: {frame['id']}")
                loaded = backend.load_image(frame["image"])
                for profile in config["profiles"]:
                    if (profile["kind"] == "fixed_vfov" and
                            frame["native_position"]["absoluteZoom"] != profile["native_zoom"]):
                        frame["skipped_profiles"].append({"profile_id": profile["id"],
                                                          "reason": "FIXED_VFOV_ZOOM_MISMATCH"})
                        continue
                    log(f"  Perfil: {profile['id']}")
                    frame["profiles"].append(backend.predict(loaded, profile))
        # Prevent a concurrent edit from silently changing the experiment inputs.
        if sha256_file(config["map_file"]) != provenance["map_sha256"]:
            raise ValueError("Map changed during execution")
        for frame in frames:
            if (sha256_file(frame["image"]) != frame["image_sha256"] or
                    sha256_file(frame["manifest"]) != frame["manifest_sha256"]):
                raise ValueError("An input changed during execution")
        raw = {"schema_version": 1, "config": config, "frames": frames, "provenance": provenance}
        # Seal predictions BEFORE loading any independent reference.
        write_json(output / "raw-predictions.json", raw)
        raw_hash = sha256_file(output / "raw-predictions.json")
        predictions_hash = canonical_hash(semantic_predictions(raw))
        report = {"schema_version": 1, "camera_id": config["camera"]["id"],
                  "input_origin": config["input_origin"],
                  "raw_file_sha256": raw_hash, "predictions_sha256": predictions_hash,
                  "finished_at_utc": utc_now(), "evaluation": evaluate(raw),
                  "frames": frames, "provenance": provenance}
        if reference_path:
            reference = json.loads(Path(reference_path).read_text(encoding="utf-8"))
            report["independent_reference"] = compare_reference(raw, reference)
            report["independent_reference"]["file_sha256"] = sha256_file(reference_path)
        write_json(output / "report.json", report)
        render_report(report, output / "report.md")
        log(f"Resultado: {report['evaluation']['status']}; previsões SHA-256: {predictions_hash}")
        return report
    except Exception as error:
        # Preserve predeclared config and partial evidence; never silently omit a failed model run.
        write_json(output / "failure.json", {"failed_at_utc": utc_now(),
                   "error_type": type(error).__name__, "completed_frames": frames,
                   "provenance": provenance, "status": "FAILED"})
        raise


class ReadOnlyCamera:
    """Narrow interface: this collector has no movement or configuration method."""
    def __init__(self, api):
        self.api = api

    def status(self):
        position = self.api.status()
        return {"azimuth": position.azimuth, "elevation": position.elevation,
                "absoluteZoom": position.zoom}

    def snapshot(self):
        request = Request(self.api.url + f"/ISAPI/Streaming/channels/{self.api.channel}01/picture",
                          method="GET", headers={"Accept": "image/jpeg"})
        with self.api.opener.open(request, timeout=self.api.timeout) as response:
            body = response.read(20 * 1024 * 1024 + 1)
            if response.status != 200 or not body.startswith(b"\xff\xd8") or len(body) > 20 * 1024 * 1024:
                raise CameraError("Invalid or oversized JPEG snapshot")
            return body


def collect_samples(camera, config, output, *, samples=4, attempts=120, interval=1,
                    settle_seconds=0.3, sleep=time.sleep):
    if (type(samples) is not int or not 2 <= samples <= 20 or type(attempts) is not int
            or not samples <= attempts <= 1000 or not 0 < interval <= 60
            or not 0 <= settle_seconds <= 10):
        raise ValueError("Invalid sampling limits")
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    manifest, events = [], []
    scale = 0.1 if config["camera"]["angle_unit"] == "tenths" else 1
    separation = config["policy"]["minimum_pan_separation_degrees"]
    try:
        for attempt in range(attempts):
            event = {"attempt": attempt, "started_at_utc": utc_now()}
            before = camera.status()
            sleep(settle_seconds)
            settled = camera.status()
            reason = None
            if before != settled:
                reason = "MOVING_BEFORE_SNAPSHOT"
            elif before["absoluteZoom"] != config["camera"]["minimum_native_zoom"]:
                reason = "NOT_AT_DECLARED_MINIMUM_ZOOM"
            elif any(angular_error(before["azimuth"] * scale, entry["native_position"]["azimuth"] * scale)
                     < separation for entry in manifest):
                reason = "DIRECTION_ALREADY_SAMPLED"
            if reason:
                event.update({"accepted": False, "reason": reason, "before": before, "settled": settled})
            else:
                image = camera.snapshot()
                after = camera.status()
                accepted = before == after
                event.update({"accepted": accepted, "before": before, "after": after,
                              "reason": None if accepted else "MOVING_DURING_SNAPSHOT"})
                if accepted:
                    name = f"frame-{len(manifest):03d}.jpg"
                    (output / name).write_bytes(image)
                    manifest.append({"file": name, "native_position": before,
                                     "timestamp_utc": utc_now(),
                                     "matching_position_before_and_after_capture": True,
                                     "position_before": before, "position_after": after,
                                     "selection": "first eligible distinct direction in temporal order"})
            events.append(event)
            write_json(output / "sampling-log.json", events)
            write_json(output / "manifest.json", manifest)
            log(f"Amostragem {attempt + 1}/{attempts}: {len(manifest)}/{samples} aceitas")
            if len(manifest) >= samples:
                break
            if attempt + 1 < attempts:
                sleep(interval)
    finally:
        write_json(output / "sampling-log.json", events)
        write_json(output / "manifest.json", manifest)
        config = json.loads(json.dumps(config))
        config["inputs"] = [{"id": "automatic", "manifest": str(output / "manifest.json")}]
        config["input_origin"] = "automatic_get_sampling"
        write_json(output / "experiment.json", config)
    return {"accepted_samples": len(manifest), "requested_samples": samples,
            "complete": len(manifest) >= samples, "camera_writes": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    run = subparsers.add_parser("run", help="Offline inference; never contacts a camera")
    run.add_argument("--config", required=True)
    run.add_argument("--output", required=True, help="New directory; overwrite is refused")
    run.add_argument("--reference", help="Optional independent headings; loaded only after predictions are sealed")
    collect = subparsers.add_parser("collect", help="Read-only API collection: status and JPEG GET only")
    collect.add_argument("--config", required=True)
    collect.add_argument("--output", required=True)
    collect.add_argument("--samples", type=int, default=4)
    collect.add_argument("--attempts", type=int, default=120)
    collect.add_argument("--interval", type=float, default=1)
    collect.add_argument("--ca-file")
    opposite = subparsers.add_parser("capture-opposite", help="Capture current view, move 180 degrees, capture and restore")
    opposite.add_argument("--config", required=True)
    opposite.add_argument("--output", required=True, help="New directory for two JPEGs and the generated experiment")
    opposite.add_argument("--exclusive-ptz", action="store_true", required=True,
                          help="Confirm external patrol/controllers are paused for this movement")
    opposite.add_argument("--ca-file")
    compare = subparsers.add_parser("compare", help="Compare repeat runs without timestamps")
    compare.add_argument("first")
    compare.add_argument("second")
    args = parser.parse_args()
    if args.command == "run":
        run_experiment(args.config, args.output, args.reference)
    elif args.command in ("collect", "capture-opposite"):
        config = load_config(args.config)
        identity = config["camera"]
        if "url" not in identity or "user" not in identity:
            raise ValueError("Collection requires camera.url and camera.user in the config")
        password = os.environ.get("PTZ_PASSWORD") or getpass.getpass("Senha da câmera: ")
        api = ISAPI(identity["url"], identity["user"], password,
                    angle_unit=identity["angle_unit"], ca_file=args.ca_file)
        if args.command == "capture-opposite":
            result = capture_opposite(api, ReadOnlyCamera(api).snapshot, config, args.output,
                                      exclusive_ptz=args.exclusive_ptz)
        else:
            result = collect_samples(ReadOnlyCamera(api), config, args.output,
                                     samples=args.samples, attempts=args.attempts, interval=args.interval)
        log(json.dumps(result))
        if not result["complete"]:
            return 2
    else:
        reports = [json.loads((Path(path) / "report.json").read_text(encoding="utf-8"))
                   for path in (args.first, args.second)]
        raws = [json.loads((Path(path) / "raw-predictions.json").read_text(encoding="utf-8"))
                for path in (args.first, args.second)]
        for path, report, raw in zip((args.first, args.second), reports, raws):
            if (sha256_file(Path(path) / "raw-predictions.json") != report["raw_file_sha256"] or
                    canonical_hash(semantic_predictions(raw)) != report["predictions_sha256"]):
                raise ValueError("Stored prediction checksum mismatch")
        same_setup = (raws[0]["config"] == raws[1]["config"] and
                      raws[0]["provenance"]["code_sha256"] == raws[1]["provenance"]["code_sha256"] and
                      raws[0]["provenance"]["model"] == raws[1]["provenance"]["model"] and
                      raws[0]["provenance"]["map_sha256"] == raws[1]["provenance"]["map_sha256"])
        same_predictions = reports[0]["predictions_sha256"] == reports[1]["predictions_sha256"]
        log(json.dumps({"same_setup": same_setup, "exact_numeric_replay": same_predictions,
                        "geographic_accuracy_proven": False}))
        if not (same_setup and same_predictions):
            return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, CameraError, RuntimeError) as error:
        print(f"Falha ({type(error).__name__}): {error}", file=sys.stderr)
        sys.exit(1)
