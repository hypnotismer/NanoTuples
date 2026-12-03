"""Submission routing and complete friend production-plan checks; no network calls."""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "submit/request_run.py"
SPEC = importlib.util.spec_from_file_location("request_run_test", SCRIPT)
request = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(request)


class ProductionPlanTests(unittest.TestCase):
    def test_dataset_inference(self):
        self.assertEqual(request.official_nano_dataset("/TT/RunIII2024Summer24MiniAODv6-150X-v3/MINIAODSIM"),
                         "/TT/RunIII2024Summer24NanoAODv15-150X-v3/NANOAODSIM")
        self.assertEqual(request.official_nano_dataset("/JetMET0/Run2024C-MINIv6NANOv15-v1/MINIAOD"),
                         "/JetMET0/Run2024C-MINIv6NANOv15-v1/NANOAOD")
        with self.assertRaisesRegex(ValueError, "pass --official-dataset"):
            request.official_nano_dataset("/TT/RunIII2024Summer24MiniAOD-140X-v1/MINIAODSIM")

    def test_routes_and_plan(self):
        with tempfile.TemporaryDirectory(prefix="test_friend_plan_") as directory:
            base = Path(directory)
            submit = base / "submit"
            submit.mkdir()
            samples = base / "samples"
            for mode in ("mc", "data"):
                sample = mode + "sample"
                path = samples / sample / "Test"
                path.mkdir(parents=True)
                dataset = ("/JetMET0/Run2024C-MINIv6NANOv15-v1/MINIAOD" if mode == "data" else
                           "/TT/RunIII2024Summer24MiniAODv6-150X-v3/MINIAODSIM")
                (path / "dataset").write_text(dataset)
                (path / "filelist").write_text(json.dumps([
                    {"file": [{"name": "/store/" + mode + "/one.root", "nevents": 20}]},
                    {"file": [{"name": "/store/" + mode + "/two.root", "nevents": 30}]}]))
                for kind in ("full", "slim", "friend"):
                    argv = [str(SCRIPT), sample, "Test", "--output-kind", kind,
                            "--max-files", "1", "--events", "7"]
                    with patch.object(request, "SUBMIT", submit), patch.object(request, "SAMPLES", samples), \
                            patch.object(request, "generate_x509up", return_value=base / "proxy"), \
                            patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                        request.main()
                    suffix = "" if kind == "full" else "_" + kind
                    jdl = submit / "jdl" / (sample + "_Test" + suffix + ".jdl")
                    script_suffix = "" if kind == "full" else "-" + kind
                    self.assertIn("run-" + mode + "-2024" + script_suffix + ".sh", jdl.read_text())
                    self.assertIn("CustomizedNanoAOD" + script_suffix + "/V0/2024/", jdl.read_text())
                    if kind == "friend":
                        plan = json.loads(jdl.with_suffix(".json").read_text())
                        self.assertIn('environment = "NANO_OFFICIAL_DATASETS=', jdl.read_text())
                        self.assertEqual(plan["friend_format"], "NanoTuples-partitioned-friend-v1")
                        self.assertEqual(len(plan["inputs"]), 1)
                        self.assertEqual(plan["inputs"][0]["expected_events"], 7)
                        self.assertEqual(plan["inputs"][0]["miniaod"], "/store/" + mode + "/one.root")
                        self.assertIn("CustomizedNanoAOD-friend/", plan["inputs"][0]["friend"])
                        self.assertEqual(plan["official_datasets"], [request.official_nano_dataset(dataset)])
                    else:
                        self.assertFalse(jdl.with_suffix(".json").exists())


if __name__ == "__main__":
    unittest.main()
