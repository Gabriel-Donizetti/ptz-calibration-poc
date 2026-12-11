"""Auditable experiment inputs and evaluation. No model or camera dependencies."""

import hashlib
import json
import math
from pathlib import Path

from geography import angular_error, calculate_north_pan, finite, validate_coordinates


DEFAULT_POLICY = {
    "minimum_distinct_views": 2,
    "minimum_pan_separation_degrees": 45,
    "maximum_profile_disagreement_degrees": 10,
    "maximum_north_disagreement_degrees": 10,
    "minimum_posterior_mass_within_15_degrees": 0.7,
}


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_hash(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False,
                                    allow_nan=False) + "\n", encoding="utf-8")


def require_keys(value, required, optional=()):
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    if set(required) - value.keys():
        raise ValueError("Missing configuration fields: " + ", ".join(sorted(set(required) - value.keys())))
    if value.keys() - set(required) - set(optional):
        raise ValueError("Unknown configuration field; check the documented schema")


def load_config(path):
    path = Path(path).resolve()
    config = json.loads(path.read_text(encoding="utf-8"))
    require_keys(config, {"schema_version", "camera", "map_file", "inputs", "profiles",
                          "gps_sigmas_meters", "rotations", "tile_radius_meters", "seed",
                          "device", "policy", "input_origin"})
    if config["schema_version"] != 1:
        raise ValueError("Unsupported experiment schema")
    if not isinstance(config["input_origin"], str) or not config["input_origin"]:
        raise ValueError("Describe the origin of the input images")
    camera = config["camera"]
    require_keys(camera, {"id", "latitude", "longitude", "angle_unit", "pan_sign",
                          "pan_sign_evidence", "minimum_native_zoom"}, {"url", "user"})
    if not isinstance(camera["id"], str) or not camera["id"]:
        raise ValueError("Camera ID must be a nonempty string")
    validate_coordinates(camera["latitude"], camera["longitude"])
    if camera["angle_unit"] not in ("tenths", "degrees"):
        raise ValueError("Explicit angle_unit must be tenths or degrees")
    if type(camera["pan_sign"]) is not int or camera["pan_sign"] not in (-1, 1):
        raise ValueError("Explicit pan_sign must be +1 or -1")
    if not isinstance(camera["pan_sign_evidence"], str) or not camera["pan_sign_evidence"]:
        raise ValueError("Describe whether the Pan sign is measured or assumed")
    if type(camera["minimum_native_zoom"]) is not int or camera["minimum_native_zoom"] < 0:
        raise ValueError("minimum_native_zoom must be a nonnegative native integer")
    if config["device"] not in ("cpu", "cuda"):
        raise ValueError("Choose cpu or cuda explicitly; no automatic fallback")
    if type(config["seed"]) is not int or not 0 <= config["seed"] < 2**32:
        raise ValueError("seed must be an unsigned 32-bit integer")
    if type(config["rotations"]) is not int or config["rotations"] < 16 or config["rotations"] % 4:
        raise ValueError("rotations must be a multiple of four, at least 16")
    if not 32 <= finite(config["tile_radius_meters"], "tile radius") <= 250:
        raise ValueError("tile_radius_meters must be between 32 and 250")
    sigmas = config["gps_sigmas_meters"]
    if not isinstance(sigmas, list) or not sigmas:
        raise ValueError("Declare a nonempty list of distinct position-prior sigmas")
    if any(finite(sigma, "GPS sigma") <= 0 for sigma in sigmas):
        raise ValueError("Position-prior sigmas must be positive")
    if len(set(sigmas)) != len(sigmas):
        raise ValueError("Position-prior sigmas must be distinct")
    if not isinstance(config["profiles"], list) or not config["profiles"]:
        raise ValueError("At least one optical profile is required")
    identifiers = set()
    for profile in config["profiles"]:
        require_keys(profile, {"id", "kind", "source"}, {"vertical_fov_degrees", "native_zoom"})
        if not isinstance(profile["id"], str) or not profile["id"] or profile["id"] in identifiers:
            raise ValueError("Optical profile IDs must be distinct strings")
        if not isinstance(profile["source"], str) or not profile["source"]:
            raise ValueError("Describe the source of each optical profile")
        identifiers.add(profile["id"])
        if profile["kind"] == "fixed_vfov":
            if not 0 < finite(profile.get("vertical_fov_degrees"), "VFOV") < 180:
                raise ValueError("Fixed VFOV must be between 0 and 180")
            if type(profile.get("native_zoom")) is not int:
                raise ValueError("A fixed VFOV must declare the native Zoom it applies to")
        elif profile["kind"] != "learned":
            raise ValueError("Unknown optical profile kind")
        elif "vertical_fov_degrees" in profile or "native_zoom" in profile:
            raise ValueError("Learned profiles cannot declare fixed optical parameters")
    policy = config["policy"]
    require_keys(policy, set(DEFAULT_POLICY))
    if type(policy["minimum_distinct_views"]) is not int or policy["minimum_distinct_views"] < 2:
        raise ValueError("Evaluation requires at least two distinct viewing directions")
    for key in ("minimum_pan_separation_degrees", "maximum_profile_disagreement_degrees",
                "maximum_north_disagreement_degrees"):
        if not 0 < finite(policy[key], key) <= 180:
            raise ValueError("Angular thresholds must be in (0, 180]")
    if not 0 <= finite(policy["minimum_posterior_mass_within_15_degrees"], "posterior threshold") <= 1:
        raise ValueError("Posterior threshold must be in [0, 1]")
    if not isinstance(config["inputs"], list) or not config["inputs"]:
        raise ValueError("Declare input manifests")
    identifiers = set()
    for source in config["inputs"]:
        require_keys(source, {"id", "manifest"})
        if not isinstance(source["id"], str) or not source["id"] or source["id"] in identifiers:
            raise ValueError("Input IDs must be distinct strings")
        identifiers.add(source["id"])
        source["manifest"] = str((path.parent / source["manifest"]).resolve())
    config["map_file"] = str((path.parent / config["map_file"]).resolve())
    # No model defaults or post-result parameter selection is introduced here.
    return config


def load_frames(config):
    frames = []
    for source in config["inputs"]:
        manifest = Path(source["manifest"])
        entries = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            raise ValueError("A manifest must be an array")
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise ValueError("Invalid frame metadata")
            image = (manifest.parent / entry["file"]).resolve()
            reasons = []
            if entry.get("matching_position_before_and_after_capture") is not True:
                reasons.append("STABILITY_NOT_CONFIRMED")
            if entry.get("passive_moving_capture"):
                reasons.append("MOVING_CAPTURE")
            native = entry.get("native_position", {})
            for field in ("azimuth", "elevation", "absoluteZoom"):
                if type(native.get(field)) is not int:
                    raise ValueError("Native PTZ fields must be explicit integers")
            scale = 0.1 if config["camera"]["angle_unit"] == "tenths" else 1
            if not 0 <= native["azimuth"] * scale <= 360 or native["absoluteZoom"] < 0:
                raise ValueError("Position is incompatible with the declared unit")
            frames.append({
                "id": f"{source['id']}:{index}", "image": str(image),
                "image_sha256": sha256_file(image),
                "manifest": str(manifest), "manifest_sha256": sha256_file(manifest),
                "native_position": native, "pan_degrees": native["azimuth"] * scale % 360,
                "capture_metadata": entry, "eligible": not reasons, "exclusion_reasons": reasons,
            })
    return frames


def diverse_poses(frames, minimum_separation):
    angles = sorted({frame["pan_degrees"] % 360 for frame in frames if frame["eligible"]})
    best = []
    # Try each possible first point, so the arbitrary 0/360 boundary does not
    # hide a valid pair on opposite sides of it (e.g. 320, 0, 40).
    for start in range(len(angles)):
        unwrapped = angles[start:] + [angle + 360 for angle in angles[:start]]
        selected = [unwrapped[0]]
        for angle in unwrapped[1:]:
            if (angle - selected[-1] >= minimum_separation and
                    selected[0] + 360 - angle >= minimum_separation):
                selected.append(angle)
        if len(selected) > len(best):
            best = [angle % 360 for angle in selected]
    return best


def circular_mean(values):
    if not values:
        return None
    x = sum(math.cos(math.radians(angle)) for angle in values)
    y = sum(math.sin(math.radians(angle)) for angle in values)
    if math.hypot(x, y) < 1e-8:
        return None
    return math.degrees(math.atan2(y, x)) % 360


def evaluate(raw):
    policy = raw["config"]["policy"]
    sign = raw["config"]["camera"]["pan_sign"]
    frames = raw["frames"]
    estimates = []
    reasons = []
    disagreements = []
    for frame in frames:
        if not frame["eligible"]:
            continue
        headings = []
        for profile in frame.get("profiles", []):
            for estimate in profile.get("estimates", []):
                heading = estimate["heading_degrees"]
                headings.append(heading)
                estimates.append({
                    "frame_id": frame["id"], "profile_id": profile["profile_id"],
                    "gps_sigma_meters": estimate["gps_sigma_meters"],
                    "heading_degrees": heading,
                    "north_pan_degrees": calculate_north_pan(heading, frame["pan_degrees"], sign),
                    "mass_within_15_degrees": estimate["mass_within_15_degrees"],
                })
        if headings:
            disagreements.append({
                "frame_id": frame["id"],
                "maximum_disagreement_degrees": max(angular_error(a, b) for a in headings for b in headings),
            })
    with_predictions = [frame for frame in frames if frame["eligible"] and
                        any(profile.get("estimates") for profile in frame.get("profiles", []))]
    views = diverse_poses(with_predictions, policy["minimum_pan_separation_degrees"])
    if not estimates:
        reasons.append("NO_USABLE_PREDICTIONS")
    if len(views) < policy["minimum_distinct_views"]:
        reasons.append("INSUFFICIENT_VIEW_DIVERSITY")
    if any(item["maximum_disagreement_degrees"] > policy["maximum_profile_disagreement_degrees"]
           for item in disagreements):
        reasons.append("PARAMETER_SENSITIVITY")
    if any(estimate["mass_within_15_degrees"] < policy["minimum_posterior_mass_within_15_degrees"]
           for estimate in estimates):
        reasons.append("AMBIGUOUS_MODEL_POSTERIOR")
    north_values = [estimate["north_pan_degrees"] for estimate in estimates]
    spread = max((angular_error(a, b) for a in north_values for b in north_values), default=None)
    if spread is not None and spread > policy["maximum_north_disagreement_degrees"]:
        reasons.append("NORTH_HYPOTHESES_DISAGREE")
    opposite_checks = []
    for index, first in enumerate(with_predictions):
        for second in with_predictions[index + 1:]:
            pan_change = (second["pan_degrees"] - first["pan_degrees"]) % 360
            if angular_error(pan_change, 180) > policy["maximum_north_disagreement_degrees"]:
                continue
            first_estimates = {(row["profile_id"], row["gps_sigma_meters"]): row for row in estimates
                               if row["frame_id"] == first["id"]}
            for row in estimates:
                key = row["profile_id"], row["gps_sigma_meters"]
                if row["frame_id"] != second["id"] or key not in first_estimates:
                    continue
                expected = sign * pan_change % 360
                observed = (row["heading_degrees"] - first_estimates[key]["heading_degrees"]) % 360
                error = angular_error(observed, expected)
                opposite_checks.append({"first_frame_id": first["id"], "second_frame_id": second["id"],
                    "profile_id": key[0], "gps_sigma_meters": key[1], "pan_change_degrees": pan_change,
                    "expected_heading_change_degrees": expected, "estimated_heading_change_degrees": observed,
                    "heading_change_error_degrees": error,
                    "within_tolerance": error <= policy["maximum_north_disagreement_degrees"]})
    if any(not row["within_tolerance"] for row in opposite_checks):
        reasons.append("OPPOSITE_VIEW_INCONSISTENCY")
    mean = circular_mean(north_values)
    if estimates and mean is None:
        reasons.append("UNDEFINED_CIRCULAR_CONSENSUS")
    return {
        "status": "INCONCLUSIVE" if reasons else "CONSISTENT_BUT_UNVALIDATED",
        "reasons": reasons, "distinct_pan_views": views,
        "per_frame_sensitivity": disagreements, "all_north_estimates": estimates,
        "opposite_view_checks": opposite_checks,
        "maximum_north_disagreement_degrees": spread,
        "candidate_north_pan_degrees": mean if not reasons else None,
        "geographic_north_confirmed": False, "calibration_applied": False,
        "policy_is_heuristic_not_a_calibrated_accuracy_guarantee": True,
    }


def compare_reference(raw, reference):
    require_keys(reference, {"schema_version", "source", "headings"})
    if reference["schema_version"] != 1 or not isinstance(reference["headings"], dict):
        raise ValueError("Invalid reference schema")
    frame_ids = {frame["id"] for frame in raw["frames"]}
    if reference["headings"].keys() - frame_ids:
        raise ValueError("Reference contains unknown frame IDs")
    for heading in reference["headings"].values():
        if not 0 <= finite(heading, "reference heading") < 360:
            raise ValueError("Reference headings must be in [0, 360)")
    rows = []
    for frame in raw["frames"]:
        if frame["id"] not in reference["headings"]:
            continue
        expected = reference["headings"][frame["id"]]
        for profile in frame.get("profiles", []):
            for estimate in profile.get("estimates", []):
                rows.append({"frame_id": frame["id"], "profile_id": profile["profile_id"],
                             "gps_sigma_meters": estimate["gps_sigma_meters"],
                             "reference_degrees": expected,
                             "error_degrees": angular_error(estimate["heading_degrees"], expected)})
    return {"source": reference["source"], "errors": rows,
            "reference_was_used_for_inference": False,
            "software_does_not_attest_reference_accuracy": True}
