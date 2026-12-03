"""ROOT payload, partition safety and integrated official/fallback connection tests."""

from array import array
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import ROOT

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import link_friend_nano as link
import partition_friend_nano as part
from test_link_friend_nano import BASE_EVENT, write_tree

DATASET = "/EGamma0/Run2024C-MINIv6NANOv15-v1/NANOAOD"
MINI = "/store/data/Run2024C/EGamma0/MINIAOD/Test/1/mini.root"


class PartitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="test_partition_nano_")
        self.path = Path(self.temp.name)
        self.events = [BASE_EVENT + i for i in (1, 2, 3)]
        self.full = self.path / "full.root"
        self.output = self.path / "friend.root"
        write_tree(self.full, self.events, custom=True, mc=True)
        root = ROOT.TFile.Open(str(self.full), "UPDATE")
        tree = root.Get("Events")
        met, weight = array("f", [0]), array("f", [0])
        mb = tree.Branch("PFMET_pt", met, "PFMET_pt/F")
        wb = tree.Branch("genWeight", weight, "genWeight/F")
        for entry in range(tree.GetEntries()):
            tree.GetEntry(entry)
            met[0] = int(tree.event) % 100 + 2000
            weight[0] = entry - 0.5
            mb.Fill()
            wb.Fill()
        tree.Write("", ROOT.TObject.kOverwrite)
        root.Close()

    def tearDown(self):
        self.temp.cleanup()

    def official(self, name, events):
        path = self.path / (name + ".root")
        write_tree(path, events)
        return str(path)

    def produce(self, official, **kwargs):
        with patch.object(link.Discovery, "candidates", return_value=official), \
                contextlib.redirect_stdout(io.StringIO()):
            return part.partition(self.full, self.output, miniaod=MINI,
                                  official_datasets=[DATASET], scratch=self.path, **kwargs)

    def connect(self, official):
        plan = self.path / "plan.json"
        plan.write_text(json.dumps({"official_datasets": [DATASET],
                                    "inputs": [{"miniaod": MINI, "friend": str(self.output),
                                                "expected_events": len(self.events)}]}))
        with patch.object(link.Discovery, "candidates", return_value=official), \
                contextlib.redirect_stdout(io.StringIO()):
            result = link.connect(plan, self.path / "connected", scratch=self.path)
        return result, link.load_connected(self.path / "connected/connections.json")

    def test_partial_keeps_full_payload_and_loader_includes_every_event(self):
        nano = self.official("nano", [self.events[2], self.events[0]])
        result = self.produce([nano], expected_events=3)
        self.assertEqual((result["friend_events"], result["full_events"]), (2, 1))
        root, events = link.open_nano(self.output)
        self.assertFalse(events.GetBranch("PFMET_pt"))
        missing = root.Get("MissingEvents")
        self.assertTrue(missing.GetBranch("PFMET_pt"))
        self.assertTrue(missing.GetBranch("AK15Puppi_inclParTMDV2_xggg_probXggg"))
        missing.GetEntry(0)
        self.assertEqual(int(missing.event), self.events[1])
        self.assertEqual(missing.PFMET_pt, self.events[1] % 100 + 2000)
        root.Close()
        result, connected = self.connect([nano])
        self.assertEqual((result["official_matched_events"], result["full_missing_events"]), (2, 1))
        df = connected.dataframe()
        data = df.AsNumpy(["event", "ak15.event", "PFMET_pt", "ak15.nAK15Puppi"])
        self.assertEqual(set(data["event"]), set(self.events))
        np.testing.assert_array_equal(data["event"], data["ak15.event"])
        for number, met in zip(data["event"], data["PFMET_pt"]):
            expected = int(number) % 100 + (2000 if number == self.events[1] else 100)
            self.assertEqual(met, expected)
        payload_names = ["AK15Puppi_pt", "AK15PuppiSubJet_mass",
                         "GenJetAK15_eta", "AK15Puppi_inclParTMDV2_xggg_probXggg"]
        original, original_tree = link.open_nano(self.full)
        expected_payload = ROOT.RDataFrame(original_tree).AsNumpy(["event"] + payload_names)
        expected_by_event = {int(number): {name: list(expected_payload[name][i]) for name in payload_names}
                             for i, number in enumerate(expected_payload["event"])}
        original.Close()
        actual_payload = df.AsNumpy(["event"] + ["ak15." + name for name in payload_names])
        for i, number in enumerate(actual_payload["event"]):
            for name in payload_names:
                self.assertEqual(list(actual_payload["ak15." + name][i]),
                                 expected_by_event[int(number)][name], name)
        self.assertEqual(df.Count().GetValue(), 3)
        self.assertEqual(df.Filter("ak15.nAK15Puppi == 0").Count().GetValue(), 1)
        full_pair = next(p for p in result["pairs"] if p.get("kind") == "full_missing")
        fallback = ROOT.TFile.Open(str(self.path / "connected" / full_pair["nano"]))
        fallback.Get("Runs").GetEntry(0)
        self.assertEqual(fallback.Get("Runs").genEventCount, 1)
        self.assertEqual(fallback.Get("Runs").genEventSumw, 0.5)
        self.assertTrue(fallback.Get("SourceRuns"))
        fallback.Close()

    def test_read_submission_plan_directly(self):
        # The input is shuffled across two official files, with gaps and a full fallback.
        one = self.official("one", [10, self.events[2], 12])
        two = self.official("two", [self.events[0], 20])
        self.produce([one, two])
        plan = self.path / "direct.json"
        plan.write_text(json.dumps({"official_datasets": [DATASET], "friend_format": part.FORMAT,
                                    "inputs": [{"miniaod": MINI, "friend": str(self.output),
                                                "expected_events": 3}]}))
        with patch.object(link.Discovery, "candidates", side_effect=AssertionError("rediscovery")), \
                patch.object(link, "keys", side_effect=AssertionError("second identifier scan")):
            connected = link.load_connected(plan)
            frame = connected.dataframe()
            for _ in range(2):
                data = frame.AsNumpy(["event", "ak15.event", "PFMET_pt", "ak15.AK15Puppi_pt"])
                np.testing.assert_array_equal(data["event"], data["ak15.event"])
                self.assertEqual(set(data["event"]), set(self.events))
                for event, met, jets in zip(data["event"], data["PFMET_pt"], data["ak15.AK15Puppi_pt"]):
                    self.assertEqual(met, int(event) % 100 + (2000 if int(event) == self.events[1] else 100))
                    self.assertEqual(len(jets), int(event) % 3)
            self.assertEqual(frame.Filter("ak15.nAK15Puppi > 0 && PFMET_pt > 0").Count().GetValue(), 2)

    def test_shared_official_and_implicit_mt(self):
        other_mini = MINI.replace("mini.root", "other.root")
        additional = [BASE_EVENT + 4, BASE_EVENT + 5]
        nano = self.official("shared", [additional[1], self.events[2], self.events[0],
                                        additional[0], self.events[1]])
        self.produce([nano])
        self.output = self.path / "other.root"
        write_tree(self.full, additional, custom=True, mc=True)
        root = ROOT.TFile.Open(str(self.full), "UPDATE")
        tree = root.Get("Events")
        met = array("f", [50])
        branch = tree.Branch("PFMET_pt", met, "PFMET_pt/F")
        for _ in additional:
            branch.Fill()
        tree.Write("", ROOT.TObject.kOverwrite)
        root.Close()
        with patch.object(link.Discovery, "candidates", return_value=[nano]):
            part.partition(self.full, self.output, miniaod=other_mini, official_datasets=[DATASET])
        plan = self.path / "direct.json"
        items = [{"miniaod": MINI, "friend": str(self.path / "friend.root"), "expected_events": 3},
                 {"miniaod": other_mini, "friend": str(self.output), "expected_events": 2}]
        plan.write_text(json.dumps({"official_datasets": [DATASET], "friend_format": part.FORMAT,
                                    "inputs": items}))
        ROOT.EnableImplicitMT(2)
        try:
            connected = link.load_connected(plan)
            columns = connected.dataframe().AsNumpy(["event", "ak15.event", "ak15.AK15Puppi_pt"])
            self.assertEqual(sorted(columns["event"]), self.events + additional)
            np.testing.assert_array_equal(columns["event"], columns["ak15.event"])
        finally:
            ROOT.DisableImplicitMT()

    def test_duplicate_missing_events_across_workers_fail(self):
        items = []
        for name in ("a", "b"):
            mini = MINI.replace("mini.root", name + ".root")
            output = self.path / (name + ".root")
            with patch.object(link.Discovery, "candidates", return_value=[]):
                part.partition(self.full, output, miniaod=mini, official_datasets=[DATASET])
            items.append({"miniaod": mini, "friend": str(output), "expected_events": 3})
        plan = self.path / "direct.json"
        plan.write_text(json.dumps({"official_datasets": [DATASET], "friend_format": part.FORMAT,
                                    "inputs": items[:1]}))
        self.assertEqual(link.load_connected(plan).dataframe().Count().GetValue(), 3)
        plan.write_text(json.dumps({"official_datasets": [DATASET], "friend_format": part.FORMAT,
                                    "inputs": items}))
        with self.assertRaisesRegex(ValueError, "Repeated full fallback event"):
            link.load_connected(plan)

    def test_all_matched_has_no_full_tree(self):
        nano = self.official("nano", self.events[::-1])
        result = self.produce([nano])
        self.assertEqual(result["full_events"], 0)
        root, tree = link.open_nano(self.output)
        self.assertEqual(tree.GetEntries(), 3)
        self.assertFalse(root.Get("MissingEvents"))
        root.Close()
        result, connected = self.connect([nano])
        self.assertEqual(result["full_missing_events"], 0)
        self.assertEqual(connected.dataframe().Count().GetValue(), 3)

    def test_all_missing_is_full_and_loadable(self):
        with patch.object(link.Discovery, "candidates", side_effect=link.NoOfficialNano("none")):
            result = part.partition(self.full, self.output, miniaod=MINI,
                                    official_datasets=[DATASET], scratch=self.path)
        self.assertEqual((result["friend_events"], result["full_events"]), (0, 3))
        result, connected = self.connect([])
        self.assertEqual(result["full_missing_events"], 3)
        self.assertEqual(connected.dataframe().Count().GetValue(), 3)

    def test_official_recovery_reuses_full_rows_as_friends(self):
        one = self.official("nano_one", self.events[:1])
        self.produce([one])
        recovered = self.official("nano_recovered", self.events[::-1])
        result, connected = self.connect([recovered])
        self.assertEqual(result["full_missing_events"], 0)
        self.assertEqual(result["official_matched_events"], 3)
        self.assertEqual(connected.dataframe().Count().GetValue(), 3)

    def test_ambiguous_match_does_not_publish(self):
        one = self.official("nano_one", self.events)
        two = self.official("nano_two", self.events[:1])
        with self.assertRaisesRegex(RuntimeError, "ambiguously"):
            self.produce([one, two])
        self.assertFalse(self.output.exists())
        self.assertTrue(self.full.exists())

    def test_discovery_failure_is_not_treated_as_missing_events(self):
        with patch.object(link.Discovery, "candidates", side_effect=RuntimeError("DAS unavailable")):
            with self.assertRaisesRegex(RuntimeError, "DAS unavailable"):
                part.partition(self.full, self.output, miniaod=MINI,
                               official_datasets=[DATASET], scratch=self.path)
        self.assertFalse(self.output.exists())
        self.assertTrue(self.full.exists())

    def test_event_count_mismatch_stops_before_dropping_payload(self):
        with self.assertRaisesRegex(RuntimeError, "event count differs"):
            self.produce([], expected_events=4)
        self.assertFalse(self.output.exists())

    def test_old_raw_friend_cannot_supply_full_missing_payload(self):
        write_tree(self.full, self.events, custom=True, mc=True)
        with self.assertRaisesRegex(RuntimeError, "full customized Nano"):
            self.produce([])
        self.assertFalse(self.output.exists())

    def test_partition_metadata_must_match_the_selected_campaign(self):
        nano = self.official("nano", self.events)
        self.produce([nano])
        root = ROOT.TFile.Open(str(self.output), "UPDATE")
        meta = json.loads(str(root.Get(part.METADATA).GetString()))
        meta["official_datasets"] = ["/EGamma0/Run2024C-JMENANOv15-v1/NANOAOD"]
        root.WriteTObject(ROOT.TObjString(json.dumps(meta)), part.METADATA, "Overwrite")
        root.Close()
        with self.assertRaisesRegex(RuntimeError, "check metadata differs"):
            self.connect([nano])


if __name__ == "__main__":
    unittest.main()
