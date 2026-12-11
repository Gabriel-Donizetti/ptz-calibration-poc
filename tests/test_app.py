import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import app
from isapi import CameraError


ROOT = Path(__file__).resolve().parents[1]


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.stdout = io.StringIO()
        stream = contextlib.redirect_stdout(self.stdout)
        stream.__enter__()
        self.addCleanup(stream.__exit__, None, None, None)

    def test_default_flow_analyzes_saved_inputs_without_camera_connection(self):
        session = self.directory / "session"
        session.mkdir()
        with patch("builtins.input", side_effect=["", ""]), patch.object(app, "ISAPI") as api, \
                patch.object(app, "new_session", return_value=session), patch.object(app, "analyze") as analyze:
            self.assertEqual(app.main(), 0)
        api.assert_not_called()
        analyze.assert_called_once_with(ROOT / "experiments/example.json", session)

    def test_declined_motion_never_connects_or_creates_session(self):
        with patch("builtins.input", side_effect=["2", "1", "n"]), \
                patch.object(app, "ISAPI") as api, patch.object(app, "new_session") as session:
            self.assertEqual(app.main(), 0)
        api.assert_not_called()
        session.assert_not_called()

    def test_capture_then_inference_only_after_verified_restoration(self):
        session = self.directory / "session"
        session.mkdir()
        events = []
        def capture(*args, **kwargs):
            events.append("capture-and-restore")
            self.assertTrue(kwargs["exclusive_ptz"])
            return {"complete": True, "restored": True}
        def analyze(*args):
            events.append("inference")
            self.assertEqual(args, (session / "capture/experiment.json", session))
        with patch("builtins.input", side_effect=["2", "1", "s"]), \
                patch.dict(app.os.environ, {"PTZ_PASSWORD": "synthetic-test-value"}), \
                patch.object(app, "new_session", return_value=session), patch.object(app, "ISAPI"), \
                patch.object(app, "capture_opposite", side_effect=capture), \
                patch.object(app, "analyze", side_effect=analyze):
            self.assertEqual(app.main(), 0)
        self.assertEqual(events, ["capture-and-restore", "inference"])
        self.assertNotIn("synthetic-test-value", (session / "execution.log").read_text())

    def test_incomplete_restore_blocks_inference(self):
        session = self.directory / "session"
        session.mkdir()
        with patch("builtins.input", side_effect=["2", "1", "s"]), \
                patch.dict(app.os.environ, {"PTZ_PASSWORD": "synthetic-test-value"}), \
                patch.object(app, "new_session", return_value=session), patch.object(app, "ISAPI"), \
                patch.object(app, "capture_opposite", return_value={"complete": True, "restored": False}), \
                patch.object(app, "analyze") as analyze:
            with self.assertRaises(RuntimeError):
                app.main()
        analyze.assert_not_called()

    def test_capture_error_blocks_inference_and_preserves_trace(self):
        session = self.directory / "session"
        session.mkdir()
        with patch("builtins.input", side_effect=["2", "1", "s"]), \
                patch.dict(app.os.environ, {"PTZ_PASSWORD": "synthetic-test-value"}), \
                patch.object(app, "new_session", return_value=session), patch.object(app, "ISAPI"), \
                patch.object(app, "capture_opposite", side_effect=CameraError("controlled test failure")), \
                patch.object(app, "analyze") as analyze:
            with self.assertRaises(CameraError):
                app.main()
        analyze.assert_not_called()
        self.assertIn("controlled test failure", (session / "execution.log").read_text())

    def test_inconclusive_is_explained_and_report_path_is_displayed(self):
        result = {"evaluation": {"status": "INCONCLUSIVE", "reasons": ["INSUFFICIENT_VIEW_DIVERSITY"],
                                  "candidate_north_pan_degrees": None}}
        with patch.object(app, "run_experiment", return_value=result):
            app.analyze("unused.json", self.directory)
        text = self.stdout.getvalue()
        self.assertIn("INCONCLUSIVO", text)
        self.assertIn("direções diferentes", text)
        self.assertIn(str(self.directory / "analysis/report.md"), text)

    def test_api_option_reads_saved_evidence_without_camera_connection(self):
        with patch("builtins.input", return_value="3"), patch.object(app, "ISAPI") as api:
            self.assertEqual(app.main(), 0)
        api.assert_not_called()
        self.assertIn("não altera a câmera", self.stdout.getvalue())

    def test_launcher_works_from_another_directory_and_can_exit(self):
        result = subprocess.run([str(ROOT / "iniciar.sh")], cwd=self.directory,
                                input="0\n", text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Analisar imagens já salvas", result.stdout)

    def test_launcher_runs_saved_api_report(self):
        result = subprocess.run([str(ROOT / "iniciar.sh")], cwd=self.directory,
                                input="3\n", text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("/homePosition", result.stdout)
        self.assertIn("não altera a câmera", result.stdout)


if __name__ == "__main__":
    unittest.main()
