"""Separate submission entries and newest-usable standard Nano selection."""

import contextlib
import fnmatch
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "submit"))
import request_run as submission
import request_run_friend as friend
import request_run_slim as slim

MC_MINI = "/TT/RunIII2024Summer24MiniAODv6-150X_mcRun3_2024_realistic_v2-v2/MINIAODSIM"
DATA_MINI = "/JetMET0/Run2024C-MINIv6NANOv15-v1/MINIAOD"


def nano(version, *, data=False, status="VALID", conditions="150X_mcRun3_2024_realistic_v2"):
    campaign = "Run2024C" if data else "RunIII2024Summer24NanoAODv15"
    processing = "Run2024C-MINIv6NANOv15" if data else campaign + "-" + conditions
    name = ("/JetMET0/" if data else "/TT/") + processing + f"-v{version}/" + ("NANOAOD" if data else "NANOAODSIM")
    return {"dataset": name, "dataset_access_type": status,
            "acquisition_era_name": campaign, "processing_version": version}


class FakeDBS:
    def __init__(self, mini, catalogue, *, related=None, aod=None, mini_status="VALID", files=3):
        self.mini = mini
        self.catalogue = catalogue
        self.related = [r["dataset"] for r in catalogue] if related is None else related
        self.aod = aod
        self.mini_status = mini_status
        self.files = files
        self.queries = []

    def get(self, api, **params):
        self.queries.append((api, params))
        if api == "datasets":
            if "primary_ds_name" in params:
                pattern = params["processed_ds_name"]
                return [r for r in self.catalogue if fnmatch.fnmatchcase(r["dataset"].split("/")[2], pattern)]
            return [{"dataset": self.mini, "dataset_access_type": self.mini_status}]
        if api == "datasetchildren":
            paths = [] if self.aod and params["dataset"] == self.mini else self.related
            return [{"child_dataset": p} for p in paths]
        if api == "datasetparents":
            return [{"parent_dataset": self.aod}] if self.aod else []
        if api == "filesummaries":
            count = self.files.get(params["dataset"], 3) if isinstance(self.files, dict) else self.files
            return [{"num_file": count, "num_event": 20}]
        raise AssertionError((api, params))


class OfficialNanoTests(unittest.TestCase):
    def resolve(self, dbs, selected=None):
        with patch.object(friend, "DBSReader", return_value=dbs), contextlib.redirect_stdout(io.StringIO()) as log:
            result = friend.official_nano_dataset(dbs.mini, Path("proxy"), selected)
        return result, log.getvalue()

    def test_latest_version_is_selected_numerically(self):
        old, latest = nano(9), nano(10)
        dbs = FakeDBS(MC_MINI, [old, latest])
        result, output = self.resolve(dbs)
        self.assertEqual(result, latest["dataset"])
        self.assertLess(output.index("Checking official Nano v10"), output.index("Selected official Nano"))
        self.assertIn("3 valid files; 20 events", output)
        self.assertNotIn("Falling back", output)

    def test_only_the_actual_associated_standard_series_is_queried(self):
        main = nano(2)
        ext = nano(99, conditions="150X_mcRun3_2024_realistic_v2_ext1")
        jme = nano(100)
        jme["dataset"] = jme["dataset"].replace("NanoAODv15-150X", "NanoAODv15-JMENanoV15_150X")
        dbs = FakeDBS(MC_MINI, [main, ext, jme], related=[main["dataset"], jme["dataset"]])
        result, output = self.resolve(dbs)
        self.assertEqual(result, main["dataset"])
        self.assertNotIn(ext["dataset"], output)
        self.assertNotIn(jme["dataset"], output)
        pattern = next(p["processed_ds_name"] for api, p in dbs.queries if api == "datasets" and "primary_ds_name" in p)
        self.assertEqual(pattern, friend.standard_nano_version(main["dataset"])[0] + "-v*")

    def test_data_standard_nano_is_found_through_shared_aod(self):
        latest = nano(3, data=True)
        aod = "/JetMET0/Run2024C-2024CDEReprocessing-v1/AOD"
        dbs = FakeDBS(DATA_MINI, [nano(1, data=True), latest], aod=aod)
        self.assertEqual(self.resolve(dbs)[0], latest["dataset"])
        self.assertIn(("datasetchildren", {"dataset": aod}), dbs.queries)

    def test_mc_rejects_a_shared_aod_without_direct_mini_production(self):
        dbs = FakeDBS(MC_MINI, [nano(1)], aod="/TT/Summer24/AODSIM")
        with self.assertRaisesRegex(RuntimeError, "no associated official standard Nano"):
            self.resolve(dbs)
        self.assertNotIn(("datasetchildren", {"dataset": dbs.aod}), dbs.queries)

    def test_incompatible_latest_falls_back_with_warning(self):
        old, latest = nano(1), nano(2)
        dbs = FakeDBS(MC_MINI, [old, latest], related=[old["dataset"]])
        result, output = self.resolve(dbs)
        self.assertEqual(result, old["dataset"])
        self.assertIn("not associated with the input MiniAOD", output)
        self.assertIn("WARNING: Falling back from Nano v2 to v1", output)

    def test_latest_without_files_queries_the_previous_version(self):
        old, latest = nano(1), nano(2)
        dbs = FakeDBS(MC_MINI, [old, latest], files={old["dataset"]: 5, latest["dataset"]: 0})
        result, output = self.resolve(dbs)
        self.assertEqual(result, old["dataset"])
        queried = [p["dataset"] for api, p in dbs.queries if api == "filesummaries"]
        self.assertEqual(queried, [latest["dataset"], old["dataset"]])
        self.assertIn("no valid files", output)
        self.assertIn("WARNING: Falling back from Nano v2 to v1", output)
        self.assertIn("5 valid files", output)

    def test_multiple_unusable_versions_are_exhausted_before_success(self):
        records = [nano(v) for v in (7, 8, 9, 10)]
        records[1]["dataset_access_type"] = "INVALID"
        dbs = FakeDBS(MC_MINI, records, related=[r["dataset"] for r in records[:3]],
                      files={records[2]["dataset"]: 0, records[0]["dataset"]: 6})
        result, output = self.resolve(dbs)
        self.assertEqual(result, records[0]["dataset"])
        for reason in ["not associated", "no valid files", "dataset status is INVALID"]:
            self.assertIn(reason, output)
        self.assertIn("Falling back from Nano v10 to v7", output)

    def test_invalid_and_in_production_revisions_fall_back(self):
        usable = nano(2)
        dbs = FakeDBS(MC_MINI, [usable, nano(3, status="INVALID"), nano(4, status="PRODUCTION")])
        result, output = self.resolve(dbs)
        self.assertEqual(result, usable["dataset"])
        self.assertIn("dataset status is INVALID", output)
        self.assertIn("dataset status is PRODUCTION", output)
        self.assertIn("Falling back from Nano v4 to v2", output)

    def test_explicit_dataset_identifies_series_but_still_tries_latest(self):
        old, latest = nano(1), nano(2)
        dbs = FakeDBS(MC_MINI, [old, latest])
        result, output = self.resolve(dbs, old["dataset"])
        self.assertEqual(result, latest["dataset"])
        self.assertIn("NOTICE:", output)

    def test_multiple_series_can_be_selected_explicitly(self):
        one, two = nano(2), nano(1, conditions="150X_mcRun3_2024_realistic_v3")
        dbs = FakeDBS(MC_MINI, [one, two])
        with self.assertRaisesRegex(RuntimeError, "Multiple associated official Nano series"):
            self.resolve(dbs)
        self.assertEqual(self.resolve(dbs, two["dataset"])[0], two["dataset"])

    def test_all_registered_versions_unusable_reports_exhaustion(self):
        for dbs in [FakeDBS(MC_MINI, [nano(1), nano(2)], files=0),
                    FakeDBS(MC_MINI, [nano(1, status="INVALID"), nano(2, status="PRODUCTION")])]:
            with self.subTest(files=dbs.files):
                with self.assertRaisesRegex(RuntimeError, "after checking every registered version"):
                    self.resolve(dbs)

    def test_bad_miniaod_missing_series_and_dbs_failures_remain_errors(self):
        with self.assertRaisesRegex(RuntimeError, "MiniAOD dataset is not VALID"):
            self.resolve(FakeDBS(MC_MINI, [nano(1)], mini_status="INVALID"))
        with self.assertRaisesRegex(RuntimeError, "no associated official standard Nano"):
            self.resolve(FakeDBS(MC_MINI, [nano(1)], related=[]))
        dbs = FakeDBS(MC_MINI, [nano(1)])
        with patch.object(dbs, "get", side_effect=RuntimeError("DBS unavailable")):
            with self.assertRaisesRegex(RuntimeError, "DBS unavailable"):
                self.resolve(dbs)


class PartialInputTests(unittest.TestCase):
    @staticmethod
    def record(name, count):
        return {"file": [{"name": name, "nevents": count}]}

    def test_mc_selection_is_sorted_and_keeps_whole_file_counts(self):
        records = [self.record(f"/store/mc/{i:02d}.root", 100 + i) for i in reversed(range(23))]
        with contextlib.redirect_stdout(io.StringIO()):
            selected, ranges = friend.partial_inputs(records, [MC_MINI], Path("proxy"), "mc", 10)
        self.assertEqual([r["file"][0]["name"] for r in selected],
                         [f"/store/mc/{i:02d}.root" for i in (0, 10, 20)])
        self.assertEqual([r["file"][0]["nevents"] for r in selected], [100, 110, 120])
        self.assertEqual(ranges, [])

    def test_data_selects_complete_lumis_across_files_and_runs(self):
        records = [self.record("/store/data/b.root", 45), self.record("/store/data/a.root", 30),
                   self.record("/store/data/c.root", 9)]
        rows = [
            {"logical_file_name": "/store/data/a.root", "run_num": 7, "lumi_section_num": 10, "event_count": 12},
            {"logical_file_name": "/store/data/a.root", "run_num": 7, "lumi_section_num": 11, "event_count": 18},
            {"logical_file_name": "/store/data/b.root", "run_num": 7, "lumi_section_num": 10, "event_count": 21},
            {"logical_file_name": "/store/data/b.root", "run_num": 8, "lumi_section_num": 20, "event_count": 24},
            {"logical_file_name": "/store/data/c.root", "run_num": 7, "lumi_section_num": 12, "event_count": 9},
        ]
        def get(api, **params):
            return [{"block_name": "block"}] if api == "blocks" else rows
        with patch.object(friend, "DBSReader") as cls, contextlib.redirect_stdout(io.StringIO()):
            cls.return_value.get.side_effect = get
            selected, ranges = friend.partial_inputs(records, [DATA_MINI], Path("proxy"), "data", 10)
        self.assertEqual([r["file"][0]["nevents"] for r in selected], [12, 45])
        self.assertEqual(ranges, ["7:10-7:10", "7:10-7:10+8:20-8:20"])
        self.assertEqual(records[1]["file"][0]["nevents"], 30)

    def test_data_metadata_failure_or_mismatch_is_fatal(self):
        for rows in ([], [{"logical_file_name": "/store/data/a.root", "run_num": 7,
                           "lumi_section_num": 10, "event_count": 2}]):
            with self.subTest(rows=rows), patch.object(friend, "DBSReader") as cls, \
                    contextlib.redirect_stdout(io.StringIO()):
                cls.return_value.get.side_effect = lambda api, **kw: [{"block_name": "b"}] if api == "blocks" else rows
                with self.assertRaisesRegex(RuntimeError, "filelist expects"):
                    friend.partial_inputs([self.record("/store/data/a.root", 30)], [DATA_MINI], Path("proxy"), "data", 10)
        with patch.object(friend, "DBSReader") as cls, contextlib.redirect_stdout(io.StringIO()):
            cls.return_value.get.side_effect = RuntimeError("DBS unavailable")
            with self.assertRaisesRegex(RuntimeError, "DBS unavailable"):
                friend.partial_inputs([self.record("/store/data/a.root", 30)], [DATA_MINI], Path("proxy"), "data", 10)

    def test_partial_jdl_carries_lumis_counts_and_separate_destinations(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            submit = base / "submit"
            sample = base / "samples" / "JetMET0" / "Test"
            sample.mkdir(parents=True)
            (sample / "dataset").write_text(DATA_MINI)
            (sample / "filelist").write_text(json.dumps([self.record("/store/data/a.root", 30)]))
            argv = [friend.__file__, "JetMET0", "Test", "--one-in", "10", "--jdl-dir", "jdl_0p1"]
            with patch.object(submission, "SUBMIT", submit), patch.object(submission, "SAMPLES", base / "samples"), \
                    patch.object(submission, "generate_x509up", return_value=base / "proxy"), \
                    patch.object(friend, "official_nano_dataset", return_value=nano(1, data=True)["dataset"]), \
                    patch.object(friend, "partial_inputs", return_value=([self.record("/store/data/a.root", 12)], ["7:10-7:10"])), \
                    patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                friend.main()
            text = (submit / "jdl_0p1" / "JetMET0_Test_friend.jdl").read_text()
            self.assertIn("$(FILEOUT) $(LUMIS)", text)
            self.assertIn("LOGPREFIX, LUMIS from (", text)
            self.assertIn("12, root://", text)
            self.assertIn(", 7:10-7:10\n", text)
            self.assertIn("CustomizedNanoAOD-friend-1of10/", text)
            self.assertIn("friend-1of10/a", text)
            self.assertFalse((submit / "jdl").exists())

    def test_partial_jobs_cannot_truncate_lumis_or_mc_files(self):
        with patch.object(sys, "argv", [friend.__file__, "a", "b", "--one-in", "10", "--events", "5"]):
            with self.assertRaisesRegex(ValueError, "complete files/lumis"):
                friend.main()


class SubmissionTests(unittest.TestCase):
    def test_each_entry_writes_only_its_own_jdl_mode(self):
        with tempfile.TemporaryDirectory(prefix="test_separate_submission_") as directory:
            base = Path(directory)
            submit = base / "submit"
            submit.mkdir()
            samples = base / "samples"
            for mode in ("mc", "data"):
                sample = mode + "sample"
                path = samples / sample / "Test"
                path.mkdir(parents=True)
                dataset = DATA_MINI if mode == "data" else MC_MINI
                latest = nano(10, data=mode == "data")
                (path / "dataset").write_text(dataset)
                (path / "filelist").write_text(json.dumps([
                    {"file": [{"name": "/store/" + mode + "/one.root", "nevents": 20}]},
                    {"file": [{"name": "/store/" + mode + "/two.root", "nevents": 30}]}]))
                for entry, kind in [(submission, "full"), (slim, "slim"), (friend, "friend")]:
                    argv = [str(Path(entry.__file__)), sample, "Test", "--max-files", "1", "--events", "7"]
                    dbs = FakeDBS(dataset, [latest])
                    with patch.object(submission, "SUBMIT", submit), patch.object(submission, "SAMPLES", samples), \
                            patch.object(submission, "generate_x509up", return_value=base / "proxy"), \
                            patch.object(friend, "DBSReader", return_value=dbs), \
                            patch.object(friend, "mc_environment", return_value={"NANO_MC_PLAN": ["v1.test"]}) as plans, \
                            patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                        entry.main()
                    suffix = "" if kind == "full" else "_" + kind
                    jdl = submit / "jdl" / (sample + "_Test" + suffix + ".jdl")
                    script_suffix = "" if kind == "full" else "-" + kind
                    text = jdl.read_text()
                    self.assertIn("run-" + mode + "-2024" + script_suffix + ".sh", text)
                    self.assertIn("CustomizedNanoAOD" + script_suffix + "/V0/2024/", text)
                    self.assertFalse(jdl.with_suffix(".json").exists())
                    self.assertIn("7, root://cms-xrd-global.cern.ch//store/" + mode + "/one.root,", text)
                    self.assertNotIn("two.root", text)
                    if kind == "friend":
                        self.assertIn(f'NANO_OFFICIAL_DATASETS={latest["dataset"]}', text)
                        self.assertIn("/friend/one", text)
                        if mode == "mc":
                            self.assertIn("NANO_MC_PLAN=$(NANO_MC_PLAN)", text)
                            plans.assert_called_once()
                        else:
                            self.assertNotIn("NANO_MC_PLAN", text)
                            plans.assert_not_called()
                    else:
                        self.assertNotIn("NANO_OFFICIAL_DATASETS", text)
                        self.assertEqual(dbs.queries, [])
                self.assertTrue(all(p.suffix == ".jdl" for p in (submit / "jdl").iterdir()))

    def test_combined_mc_sample_assigns_the_exact_dataset_to_each_job(self):
        old_mini = MC_MINI.replace("v2-v2/", "v2-v1/")
        targets = {old_mini: nano(7)["dataset"], MC_MINI: nano(9)["dataset"]}
        records = [PartialInputTests.record(
            f"/store/mc/RunIII2024Summer24MiniAODv6/TT/MINIAODSIM/150X_mcRun3_2024_realistic_v2-v{v}/01/{v}.root", 10
        ) for v in (2, 1)]
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sample = base / "samples/TT/Test"
            sample.mkdir(parents=True)
            (sample / "dataset").write_text(old_mini + "\n" + MC_MINI)
            (sample / "filelist").write_text(json.dumps(records))
            with patch.object(submission, "SUBMIT", base / "submit"), patch.object(submission, "SAMPLES", base / "samples"), \
                    patch.object(submission, "generate_x509up", return_value=base / "proxy"), \
                    patch.object(friend, "official_nano_dataset", side_effect=lambda d, *args: targets[d]), \
                    patch.object(friend, "DBSReader"), \
                    patch.object(friend, "build_plans", side_effect=lambda db, ds, names:
                                 {n: "v1." + ds.split("/")[-2][-1] for n in names}) as plans, \
                    patch.object(sys, "argv", [friend.__file__, "TT", "Test"]), contextlib.redirect_stdout(io.StringIO()):
                friend.main()
            lines = (base / "submit/jdl/TT_Test_friend.jdl").read_text().splitlines()
            self.assertEqual(plans.call_count, 2)
            self.assertIn('environment = "NANO_OFFICIAL_DATASETS=$(NANO_OFFICIAL_DATASETS) '
                          'NANO_MC_PLAN=$(NANO_MC_PLAN)"', lines)
            self.assertIn("Queue NEVENT, FILEIN, FILEOUT, LOGPREFIX, NANO_OFFICIAL_DATASETS, NANO_MC_PLAN from (", lines)
            jobs = [row for row in lines if row.startswith("10, ")]
            self.assertEqual([row.rsplit(", ", 2)[1:] for row in jobs],
                             [[targets[MC_MINI], "v1.9"], [targets[old_mini], "v1.7"]])

    def test_full_and_slim_do_not_accept_friend_specific_arguments(self):
        for entry in (submission, slim):
            with self.subTest(entry=entry.__name__), patch.object(sys, "argv", [entry.__file__, "a", "b", "--official-dataset", "x"]), \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    entry.main()
                self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
