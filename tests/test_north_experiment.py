import copy
import json
from pathlib import Path
import socket
import tempfile
import unittest

from north_analysis import (DEFAULT_POLICY, canonical_hash, compare_reference,
                            diverse_poses, evaluate, load_config, load_frames, write_json)
from north_backend import offline_network
from north_experiment import collect_samples, run_experiment, semantic_predictions


ROOT = Path(__file__).resolve().parents[1]


def frame(identifier, pan, heading, *, eligible=True, mass=0.95):
    return {"id": identifier, "pan_degrees": pan, "eligible": eligible,
            "profiles": [{"profile_id": "learned", "estimates": [
                {"heading_degrees": heading, "gps_sigma_meters": 5,
                 "mass_within_15_degrees": mass}]}]}


def raw(frames):
    return {"config": {"policy": DEFAULT_POLICY, "camera": {"pan_sign": 1}}, "frames": frames}


class EvaluationTests(unittest.TestCase):
    def test_wraparound_consistent_views_still_not_geographic_validation(self):
        result = evaluate(raw([frame("a", 10, 20), frame("b", 100, 110)]))
        self.assertEqual(result["status"], "CONSISTENT_BUT_UNVALIDATED")
        self.assertAlmostEqual(result["candidate_north_pan_degrees"], 350)
        self.assertFalse(result["geographic_north_confirmed"])
        self.assertFalse(result["calibration_applied"])

    def test_repeated_pose_does_not_count_as_independent_view(self):
        result = evaluate(raw([frame("a", 10, 20), frame("b", 10, 20)]))
        self.assertIn("INSUFFICIENT_VIEW_DIVERSITY", result["reasons"])
        self.assertIsNone(result["candidate_north_pan_degrees"])

    def test_diversity_across_zero_boundary(self):
        frames = [frame(str(angle), angle, 0) for angle in (0, 40, 320)]
        self.assertEqual(len(diverse_poses(frames, 45)), 2)

    def test_all_profiles_and_sigmas_count_no_best_profile_selection(self):
        frames = [frame("a", 10, 20), frame("b", 100, 110)]
        frames[0]["profiles"].append({"profile_id": "fixed", "estimates": [
            {"heading_degrees": 140, "gps_sigma_meters": 15, "mass_within_15_degrees": .99}]})
        result = evaluate(raw(frames))
        self.assertIn("PARAMETER_SENSITIVITY", result["reasons"])
        self.assertIn("NORTH_HYPOTHESES_DISAGREE", result["reasons"])
        self.assertEqual(len(result["all_north_estimates"]), 3)

    def test_excluded_frame_cannot_supply_estimates(self):
        result = evaluate(raw([frame("a", 10, 20), frame("b", 100, 110),
                               frame("moving", 200, 0, eligible=False)]))
        self.assertEqual(len(result["all_north_estimates"]), 2)
        self.assertEqual(result["status"], "CONSISTENT_BUT_UNVALIDATED")

    def test_diffuse_posterior_is_inconclusive(self):
        result = evaluate(raw([frame("a", 10, 20, mass=.1), frame("b", 100, 110)]))
        self.assertIn("AMBIGUOUS_MODEL_POSTERIOR", result["reasons"])

    def test_opposite_pair_reports_rotation_without_claiming_absolute_north(self):
        result = evaluate(raw([frame("a", 10, 50), frame("b", 190, 230)]))
        self.assertEqual(result["status"], "CONSISTENT_BUT_UNVALIDATED")
        check = result["opposite_view_checks"][0]
        self.assertEqual(check["estimated_heading_change_degrees"], 180)
        self.assertEqual(check["heading_change_error_degrees"], 0)
        self.assertTrue(check["within_tolerance"])
        self.assertAlmostEqual(result["candidate_north_pan_degrees"], 320)
        self.assertFalse(result["geographic_north_confirmed"])

    def test_opposite_pair_same_predicted_heading_fails(self):
        result = evaluate(raw([frame("a", 10, 50), frame("b", 190, 50)]))
        self.assertIn("OPPOSITE_VIEW_INCONSISTENCY", result["reasons"])
        self.assertEqual(result["opposite_view_checks"][0]["heading_change_error_degrees"], 180)

    def test_opposite_pair_uses_measured_pan_change_and_declared_sign(self):
        value = raw([frame("a", 10, 50), frame("b", 189.9, 230.1)])
        value["config"]["camera"]["pan_sign"] = -1
        check = evaluate(value)["opposite_view_checks"][0]
        self.assertAlmostEqual(check["pan_change_degrees"], 179.9)
        self.assertAlmostEqual(check["expected_heading_change_degrees"], 180.1)
        self.assertAlmostEqual(check["heading_change_error_degrees"], 0)

    def test_counterclockwise_convention(self):
        value = raw([frame("a", 340, 20), frame("b", 250, 110)])
        value["config"]["camera"]["pan_sign"] = -1
        result = evaluate(value)
        self.assertAlmostEqual(result["candidate_north_pan_degrees"], 0)

    def test_reference_comparison_never_changes_predictions(self):
        value = raw([frame("a", 10, 359)])
        before = canonical_hash(value)
        result = compare_reference(value, {"schema_version": 1, "source": "survey",
                                          "headings": {"a": 1}})
        self.assertEqual(result["errors"][0]["error_degrees"], 2)
        self.assertEqual(before, canonical_hash(value))
        self.assertFalse(result["reference_was_used_for_inference"])


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.config = load_config(ROOT / "experiments/example.json")
        self.config["map_file"] = str(self.directory / "map.osm")
        Path(self.config["map_file"]).write_text("<osm/>")
        entries = []
        for i, pan in enumerate((100, 1000)):
            name = f"image-{i}.jpg"
            (self.directory / name).write_bytes(b"jpeg-placeholder")
            entries.append({"file": name, "native_position": {
                "azimuth": pan, "elevation": 0, "absoluteZoom": 10},
                "matching_position_before_and_after_capture": True})
        self.manifest = self.directory / "manifest.json"
        write_json(self.manifest, entries)
        self.config["inputs"] = [{"id": "input", "manifest": str(self.manifest)}]
        self.path = self.directory / "config.json"
        write_json(self.path, self.config)

    def test_legacy_missing_stability_evidence_rejected(self):
        entries = json.loads(self.manifest.read_text())
        del entries[0]["matching_position_before_and_after_capture"]
        entries[1]["passive_moving_capture"] = True
        write_json(self.manifest, entries)
        frames = load_frames(self.config)
        self.assertFalse(any(item["eligible"] for item in frames))
        self.assertIn("MOVING_CAPTURE", frames[1]["exclusion_reasons"])

    def test_empty_manifest_is_rejected_before_model_loading(self):
        write_json(self.manifest, [])
        class Backend:
            def __init__(inner, config):
                self.fail("Empty examples must never initialize the real model")
        with self.assertRaisesRegex(ValueError, "Manifest sem capturas"):
            run_experiment(self.path, self.directory / "empty-run", backend_factory=Backend)
        self.assertFalse((self.directory / "empty-run").exists())

    def test_malformed_config_rejected(self):
        for field, value in (("gps_sigmas_meters", [[1]]), ("rotations", 127), ("seed", True)):
            with self.subTest(field=field):
                config = copy.deepcopy(self.config)
                config[field] = value
                write_json(self.path, config)
                with self.assertRaises(ValueError):
                    load_config(self.path)

    def test_offline_context_blocks_connection_and_restores_api(self):
        original = socket.create_connection
        with offline_network():
            with self.assertRaises(RuntimeError):
                socket.create_connection(("127.0.0.1", 9))
        self.assertIs(socket.create_connection, original)

    def test_replay_digest_and_reference_sealed_after_inference(self):
        reference = self.directory / "reference.json"
        captured = []
        class Backend:
            provenance = {"backend": "unit-test fake; no accuracy evidence"}
            def __init__(inner, config):
                self.assertFalse(reference.exists())
            def load_image(inner, path):
                captured.append(Path(path).name)
                return path
            def predict(inner, image, profile):
                self.assertFalse(reference.exists())
                if len(captured) == 2 and profile["id"] == "learned":
                    write_json(reference, {"schema_version": 1, "source": "test only",
                                           "headings": {"input:0": 123}})
                return {"profile_id": profile["id"], "estimates": [{
                    "heading_degrees": 20 if "0" in image else 110,
                    "gps_sigma_meters": 5, "mass_within_15_degrees": .95}]}
        output = self.directory / "run"
        report = run_experiment(self.path, output, reference, backend_factory=Backend)
        self.assertEqual(len(captured), 2)
        self.assertFalse(report["independent_reference"]["reference_was_used_for_inference"])
        raw_data = json.loads((output / "raw-predictions.json").read_text())
        self.assertEqual(report["predictions_sha256"], canonical_hash(semantic_predictions(raw_data)))
        self.assertNotIn("independent_reference", raw_data)
        with self.assertRaises(FileExistsError):
            run_experiment(self.path, output, backend_factory=Backend)

    def test_fixed_vfov_not_applied_at_other_zoom(self):
        entries = json.loads(self.manifest.read_text())
        entries[0]["native_position"]["absoluteZoom"] = 38
        write_json(self.manifest, entries)
        calls = []
        class Backend:
            provenance = {}
            def __init__(inner, config): pass
            def load_image(inner, path): return path
            def predict(inner, image, profile):
                calls.append((Path(image).name, profile["id"]))
                return {"profile_id": profile["id"], "estimates": []}
        report = run_experiment(self.path, self.directory / "run", backend_factory=Backend)
        self.assertNotIn(("image-0.jpg", "fixed-34.4"), calls)
        self.assertEqual(report["frames"][0]["skipped_profiles"][0]["reason"], "FIXED_VFOV_ZOOM_MISMATCH")

    def test_read_only_sampler_rejects_motion_and_duplicate_direction(self):
        def pose(pan):
            return {"azimuth": pan, "elevation": 0, "absoluteZoom": 10}
        positions = iter([pose(0), pose(1),  # moving before capture
                          pose(100), pose(100), pose(101),  # moving during capture
                          pose(100), pose(100), pose(100),  # accepted first
                          pose(100), pose(100),  # repeated direction rejected
                          pose(1000), pose(1000), pose(1000)])
        class Camera:
            # No write API exists on this test object.
            def status(inner): return next(positions)
            def snapshot(inner): return b"\xff\xd8test"
        output = self.directory / "collect"
        result = collect_samples(Camera(), self.config, output, samples=2, attempts=5,
                                 sleep=lambda seconds: None)
        self.assertTrue(result["complete"])
        self.assertEqual(result["camera_writes"], 0)
        manifest = json.loads((output / "manifest.json").read_text())
        self.assertEqual([item["native_position"]["azimuth"] for item in manifest], [100, 1000])
        events = json.loads((output / "sampling-log.json").read_text())
        self.assertEqual([item["reason"] for item in events if not item["accepted"]],
                         ["MOVING_BEFORE_SNAPSHOT", "MOVING_DURING_SNAPSHOT", "DIRECTION_ALREADY_SAMPLED"])
        self.assertEqual(load_config(output / "experiment.json")["input_origin"], "automatic_get_sampling")


if __name__ == "__main__":
    unittest.main()
