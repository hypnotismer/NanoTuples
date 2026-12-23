"""Retag workers only need an indexed friend, a model and access to the source Mini."""

import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "submit"))
import request_run as submission
import request_run_friend as friend
import request_run_retag as retag


class RetagSubmissionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.submit = self.base / "submit"
        mock = patch.object(submission, "SUBMIT", self.submit)
        mock.start()
        self.addCleanup(mock.stop)
        self.args = argparse.Namespace(
            tagger="Xggg", mode=None, jdl_dir=Path("jdl_retag"), output="root://test//retag",
            input="root://test//friends/V0/2024/MC/TT/Summer24",
        )

    def test_index_opt_in(self):
        sample = self.base / "samples" / "JetMET0" / "Test"
        sample.mkdir(parents=True)
        (sample / "dataset").write_text("/JetMET0/Run2024C-MINIv6NANOv15-v1/MINIAOD")
        record = {"file": [{"name": "/store/data/a.root", "nevents": 9}]}
        (sample / "filelist").write_text(json.dumps([record]))
        argv = [friend.__file__, "JetMET0", "Test", "--save-ak15-index"]
        with patch.object(sys, "argv", argv), patch.object(submission, "SAMPLES", self.base / "samples"), \
                patch.object(submission, "generate_x509up", return_value=self.base / "proxy"), \
                patch.object(friend, "official_nano_dataset", return_value="/JetMET0/Test/NANOAOD"):
            friend.main()
        jdl, = (self.submit / "jdl").iterdir()
        self.assertEqual(jdl.name, "JetMET0_Test_friend_index.jdl")
        self.assertIn("NANO_SAVE_AK15_INDEX=1", jdl.read_text())
        self.assertIn("CustomizedNanoAOD-friend-index/V0/2024/Data", jdl.read_text())

    def test_full_index_opt_in(self):
        sample = self.base / "samples" / "WZR" / "Private"
        sample.mkdir(parents=True)
        (sample / "dataset").write_text("root://site//store/user/test/MC/WZR")
        record = {"file": [{"name": "root://site//store/user/test/MC/WZR/1.root", "nevents": 100}]}
        (sample / "filelist").write_text(json.dumps([record]))
        argv = [submission.__file__, "WZR", "Private", "--save-ak15-index"]
        with patch.object(sys, "argv", argv), patch.object(submission, "SAMPLES", self.base / "samples"), \
                patch.object(submission, "generate_x509up", return_value=self.base / "proxy"):
            submission.main()
        text = (self.submit / "jdl" / "WZR_Private.jdl").read_text()
        self.assertIn("NANO_SAVE_AK15_INDEX=1", text)
        self.assertIn("CustomizedNanoAOD/V0/2024/MC/WZR/Private/1.root", text)
        self.assertNotIn("NANO_OFFICIAL_DATASETS", text)

    def test_one_retag_job_per_input(self):
        inputs = [{"file": [{"name": self.args.input + "/" + n}]} for n in ["b.root", "a.root"]]
        with patch.object(submission, "scan_dataset", return_value=inputs):
            jdl = retag.prepare(self.args, self.base / "proxy")
        contents = jdl.read_text()
        self.assertIn("run-mc-2024-retag.sh", contents)
        self.assertIn("transfer_input_files = " + str(self.submit / "run_retag.sh"), contents)
        self.assertNotIn("NANO_OFFICIAL_DATASETS", contents)
        self.assertEqual(contents.count("root://test//retag/Xggg/V0/2024/MC/TT/Summer24/"), 2)
        self.assertIn("a.root, root://test//retag/Xggg/V0/2024/MC/TT/Summer24/a.root", contents)

    def test_data_single_file_no_listing(self):
        self.args.input = "/eos/user/z/test/V0/2024/Data/EGamma0/Run2024C/part.root"
        self.args.tagger = "GloParTv2"
        with patch.object(submission, "scan_dataset", side_effect=AssertionError):
            jdl = retag.prepare(self.args, self.base / "proxy")
        text = jdl.read_text()
        self.assertIn("run-data-2024-retag.sh", text)
        self.assertIn("GloParTv2/V0/2024/Data/EGamma0/Run2024C/part.root", text)

    def test_cannot_overwrite_input(self):
        self.args.input = self.args.output + "/Xggg/V0/2024/MC/TT/Summer24/a.root"
        with self.assertRaisesRegex(ValueError, "overwrite"):
            retag.prepare(self.args, self.base / "proxy")
