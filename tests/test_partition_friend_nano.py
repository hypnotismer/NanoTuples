"""Production matching, embedded entry maps and full-payload fallback checks."""

from array import array
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import ROOT

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import partition_friend_nano as part
from friend_nano import COLLECTIONS, KEY_TYPE

BASE_EVENT = 2**53


def write_tree(path, events, *, custom=False, mc=False, miniaod=None, run_number=1, lumi_number=2):
    output = ROOT.TFile.Open(str(path), "RECREATE")
    tree = ROOT.TTree("Events", "Events")
    run, lumi, event = array("I", [run_number]), array("I", [lumi_number]), array("Q", [0])
    tree.Branch("run", run, "run/i")
    tree.Branch("luminosityBlock", lumi, "luminosityBlock/i")
    tree.Branch("event", event, "event/l")
    counts, values = {}, {}
    if custom:
        collections = COLLECTIONS if mc else COLLECTIONS[:2]
        for collection in collections:
            counts[collection] = array("I", [0])
            tree.Branch("n" + collection, counts[collection], "n" + collection + "/i")
            for field in ("pt", "eta", "phi", "mass"):
                name = collection + "_" + field
                values[name] = array("f", [0] * 8)
                tree.Branch(name, values[name], name + "[n" + collection + "]/F")
        for name in ("AK15Puppi_inclParTMDV2_xggg_probXggg", "AK15Puppi_globalParT2_probHgg"):
            values[name] = array("f", [0] * 8)
            tree.Branch(name, values[name], name + "[nAK15Puppi]/F")
    else:
        met = array("f", [0])
        tree.Branch("PFMET_pt", met, "PFMET_pt/F")
    for number in events:
        event[0] = number
        if custom:
            for collection, count in counts.items():
                count[0] = number % 3
            for index, (name, value) in enumerate(values.items()):
                for jet in range(8):
                    value[jet] = number % 100 + index * 10 + jet
        else:
            met[0] = number % 100 + 100
        tree.Fill()
    tree.Write()
    for name in ("Runs", "LuminosityBlocks"):
        metadata = ROOT.TTree(name, name)
        value = array("d", [456 if custom else 123])
        metadata.Branch("testSum", value, "testSum/D")
        metadata.Fill()
        metadata.Write()
    output.WriteTObject(ROOT.TObjString("test-nano"), "tag")
    if miniaod:
        output.WriteTObject(ROOT.TObjString(miniaod), "sourceMiniAOD")
    output.Close()


DATASET = "/EGamma0/Run2024C-MINIv6NANOv15-v1/NANOAOD"
MINI = "/store/data/Run2024C/EGamma0/MINIAOD/Test/1/mini.root"


def write_full(path, events):
    write_tree(path, events, custom=True, mc=True)
    root = ROOT.TFile.Open(str(path), "UPDATE")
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

class PartitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="test_partition_nano_")
        self.path = Path(self.temp.name)
        self.events = [BASE_EVENT + i for i in (1, 2, 3)]
        self.full = self.path / "full.root"
        self.output = self.path / "friend.root"
        write_full(self.full, self.events)

    def tearDown(self):
        self.temp.cleanup()

    def official(self, name, events):
        path = self.path / (name + ".root")
        write_tree(path, events)
        return str(path)

    def produce(self, official, **kwargs):
        with patch.object(part.Discovery, "candidates", return_value=official):
            return part.partition(self.full, self.output, miniaod=MINI,
                                  official_datasets=[DATASET], scratch=self.path, **kwargs)

    def test_partial_keeps_exact_payload_and_source_metadata(self):
        nano = self.official("nano", [self.events[2], self.events[0]])
        result = self.produce([nano], expected_events=3)
        self.assertEqual((result["friend_events"], result["full_events"]), (2, 1))
        original, full = part.open_nano(self.full)
        root, events = part.open_nano(self.output)
        try:
            self.assertFalse(events.GetBranch("PFMET_pt"))
            missing = root.Get("MissingEvents")
            self.assertEqual({b.GetName() for b in missing.GetListOfBranches()},
                             {b.GetName() for b in full.GetListOfBranches()})
            missing.GetEntry(0)
            self.assertEqual(int(missing.event), self.events[1])
            self.assertEqual(missing.PFMET_pt, self.events[1] % 100 + 2000)
            self.assertEqual(missing.genWeight, 0.5)
            names = ["AK15Puppi_pt", "AK15PuppiSubJet_mass", "GenJetAK15_eta",
                     "AK15Puppi_inclParTMDV2_xggg_probXggg", "AK15Puppi_globalParT2_probHgg"]
            source = ROOT.RDataFrame(full).AsNumpy(["event"] + names)
            expected = {int(number): {name: list(source[name][i]) for name in names}
                        for i, number in enumerate(source["event"])}
            for tree in (events, missing):
                actual = ROOT.RDataFrame(tree).AsNumpy(["event"] + names)
                for i, number in enumerate(actual["event"]):
                    for name in names:
                        self.assertEqual(list(actual[name][i]), expected[int(number)][name], name)
            self.assertEqual(events.GetEntries() + missing.GetEntries(), len(self.events))
            stored = json.loads(str(root.Get(part.METADATA).GetString()))
            self.assertEqual(stored, result)
            self.assertEqual(stored["format"], "NanoTuples-mapped-friend-v2")
            self.assertEqual(stored["official_datasets"], [DATASET])
            self.assertEqual(stored["missing_lumis"], [{"run": 1, "luminosityBlock": 2, "events": 1}])
            self.assertEqual(str(root.Get("sourceMiniAOD").GetString()), MINI)
            self.assertEqual(str(root.Get("tag").GetString()), "test-nano")
            for name in ("Runs", "LuminosityBlocks"):
                root.Get(name).GetEntry(0)
                self.assertEqual(root.Get(name).testSum, 456)
        finally:
            root.Close()
            original.Close()

    def test_stored_entry_map_covers_shuffled_files_and_gaps(self):
        one = self.official("one", [10, self.events[2], 12])
        two = self.official("two", [self.events[0], 20])
        result = self.produce([two, one])
        self.assertEqual([f["uri"] for f in result["official_files"]], [one, two])
        self.assertEqual([f["ranges"] for f in result["official_files"]], [[[1, 2]], [[0, 1]]])
        root, tree = part.open_nano(self.output)
        try:
            np.testing.assert_array_equal(part.keys(tree)["event"], [self.events[2], self.events[0]])
            offset = 0
            for record in result["official_files"]:
                official, entries = part.open_remote(record["uri"])
                try:
                    self.assertEqual(record["uuid"], official.GetUUID().AsString())
                    self.assertEqual(record["events"], entries.GetEntries())
                    for start, stop in record["ranges"]:
                        for entry in range(start, stop):
                            entries.GetEntry(entry)
                            tree.GetEntry(offset)
                            self.assertEqual(int(tree.event), int(entries.event))
                            offset += 1
                finally:
                    official.Close()
            self.assertEqual(offset, tree.GetEntries())
        finally:
            root.Close()

    def test_all_matched_compacts_ranges_and_retains_zero_jet_events(self):
        nano = self.official("nano", self.events[::-1])
        result = self.produce([nano])
        self.assertEqual(result["full_events"], 0)
        self.assertEqual(result["official_files"][0]["ranges"], [[0, 3]])
        root, tree = part.open_nano(self.output)
        try:
            self.assertEqual(tree.GetEntries(), 3)
            self.assertFalse(root.Get("MissingEvents"))
            np.testing.assert_array_equal(part.keys(tree)["event"], self.events[::-1])
            self.assertEqual(ROOT.RDataFrame(tree).Filter("nAK15Puppi == 0").Count().GetValue(), 1)
        finally:
            root.Close()

    def test_all_missing_keeps_full_schema(self):
        with patch.object(part.Discovery, "candidates", side_effect=part.NoOfficialNano("none")):
            result = part.partition(self.full, self.output, miniaod=MINI, official_datasets=[DATASET])
        self.assertEqual((result["friend_events"], result["full_events"]), (0, 3))
        self.assertEqual(result["official_files"], [])
        root, tree = part.open_nano(self.output)
        original, full = part.open_nano(self.full)
        try:
            self.assertEqual(tree.GetEntries(), 0)
            missing = root.Get("MissingEvents")
            np.testing.assert_array_equal(part.keys(missing), part.keys(full))
            self.assertEqual({b.GetName() for b in missing.GetListOfBranches()},
                             {b.GetName() for b in full.GetListOfBranches()})
        finally:
            root.Close()
            original.Close()

    def test_ambiguous_match_does_not_publish(self):
        one = self.official("nano_one", self.events)
        two = self.official("nano_two", self.events[:1])
        with self.assertRaisesRegex(RuntimeError, "ambiguously"):
            self.produce([one, two])
        self.assertFalse(self.output.exists())
        self.assertTrue(self.full.exists())

    def test_discovery_failure_is_not_treated_as_missing_events(self):
        with patch.object(part.Discovery, "candidates", side_effect=RuntimeError("DAS unavailable")):
            with self.assertRaisesRegex(RuntimeError, "DAS unavailable"):
                part.partition(self.full, self.output, miniaod=MINI, official_datasets=[DATASET])
        self.assertFalse(self.output.exists())
        self.assertTrue(self.full.exists())

    def test_official_read_failure_does_not_publish(self):
        with patch.object(part, "open_remote", side_effect=RuntimeError("EOS unavailable")):
            with self.assertRaisesRegex(RuntimeError, "EOS unavailable"):
                self.produce(["root://example//store/data/nano.root"])
        self.assertFalse(self.output.exists())
        self.assertTrue(self.full.exists())

    def test_duplicate_input_or_official_ids_do_not_publish(self):
        duplicate = [self.events[0], self.events[0]]
        nano = self.official("duplicate", duplicate)
        with self.assertRaisesRegex(RuntimeError, "Duplicate event identifiers"):
            self.produce([nano])
        self.assertFalse(self.output.exists())
        write_full(self.full, duplicate)
        with self.assertRaisesRegex(RuntimeError, "Duplicate event identifiers"):
            self.produce([])
        self.assertFalse(self.output.exists())

    def test_event_count_mismatch_stops_before_dropping_payload(self):
        with self.assertRaisesRegex(RuntimeError, "event count differs"):
            self.produce([], expected_events=4)
        self.assertFalse(self.output.exists())

    def test_data_lumi_mismatch_accepts_exact_selected_ids_in_any_order(self):
        raw = np.array([(1, 3, 5), (2, 2, 6)] +
                       [(1, 2, e) for e in reversed(self.events)], dtype=KEY_TYPE)
        with patch.object(part, "read_file_keys", return_value=(raw, "mini-uuid")) as read:
            result = self.produce([], expected_events=1, lumi_ranges="1:1-1:2+2:3-2:5")
        read.assert_called_once_with("root://cms-xrd-global.cern.ch/" + MINI, None, mini=True)
        self.assertEqual(result["lumi_count_check"],
                         {"mini_uuid": "mini-uuid", "dbs_events": 1, "selected_mini_events": 3})
        self.assertEqual(result["full_events"], 3)

    def test_data_lumi_mismatch_rejects_missing_extra_duplicate_or_wrong_ids(self):
        rows = [(1, 2, e) for e in self.events]
        for label, events in [
            ("missing", rows + [(1, 2, 9)]),
            ("extra", rows[:-1]),
            ("duplicate", rows[:-1] + [rows[0]]),
            ("different event", rows[:-1] + [(1, 2, self.events[-1] + 1)]),
            ("different lumi", rows[:-1] + [(1, 3, self.events[-1])]),
            ("different run", rows[:-1] + [(2, 2, self.events[-1])]),
        ]:
            with self.subTest(label=label), patch.object(
                    part, "read_file_keys", return_value=(np.array(events, dtype=KEY_TYPE), "uuid")):
                with self.assertRaisesRegex(RuntimeError, "event IDs differ"):
                    self.produce([], expected_events=4, lumi_ranges="1:2-1:3+2:2-2:2")
                self.assertFalse(self.output.exists())

    def test_data_lumi_count_match_does_not_reopen_mini(self):
        with patch.object(part, "read_file_keys") as read:
            result = self.produce([], expected_events=3, lumi_ranges="1:2-1:2")
        read.assert_not_called()
        self.assertNotIn("lumi_count_check", result)

    def test_data_lumi_read_failure_does_not_publish(self):
        with patch.object(part, "read_file_keys", side_effect=RuntimeError("read failed")):
            with self.assertRaisesRegex(RuntimeError, "read failed"):
                self.produce([], expected_events=4, lumi_ranges="1:2-1:2")
        self.assertFalse(self.output.exists())

    def test_lumi_range_union_is_inclusive_and_preserves_physical_order(self):
        raw = np.array([(1, 1, 5), (2, 5, 9), (2, 4, 8), (1, 2, 6), (1, 3, 7)], dtype=KEY_TYPE)
        selected = part.selected_mini_keys(raw, "2:3-2:4+1:2-2:3+1:2-1:2")
        np.testing.assert_array_equal(selected, raw[[2, 3, 4]])
        for invalid in ("1:2", "1:3-1:2", "1:0-1:2", "1:1-1:4294967296", "1:2-1:2+"):
            with self.subTest(interval=invalid), self.assertRaises(ValueError):
                part.selected_mini_keys(raw, invalid)

    def test_old_raw_friend_cannot_supply_full_missing_payload(self):
        write_tree(self.full, self.events, custom=True, mc=True)
        with self.assertRaisesRegex(RuntimeError, "full customized Nano"):
            self.produce([])
        self.assertFalse(self.output.exists())


class DiscoveryTests(unittest.TestCase):
    def test_invalid_dbs_file_is_rejected_and_metadata_is_cached(self):
        discovery = part.Discovery([])
        path = "/store/data/nano.root"
        result = SimpleNamespace(returncode=0, stderr="", stdout=json.dumps([
            {"file": [{"name": path, "is_file_valid": 0}]}]))
        with patch.object(part.subprocess, "run", return_value=result) as query:
            self.assertFalse(discovery.valid(path))
            self.assertFalse(discovery.valid(path))
            self.assertEqual(query.call_count, 1)

    def test_discovery_uses_shared_aod_parent_and_excludes_other_campaigns(self):
        official = "/store/data/Run2024C/EGamma0/NANOAOD/MINIv6NANOv15-v1/1/n.root"
        derived = "/store/data/Run2024C/EGamma0/NANOAOD/BTVNANOv15-v1/1/b.root"
        discovery = part.Discovery([DATASET])
        def query(relation, path):
            if path == "/mini":
                return [derived] if relation == "child" else ["/store/data/AOD/parent.root"]
            return [derived, official]
        with patch.object(discovery, "query", side_effect=query), patch.object(discovery, "valid", return_value=True):
            self.assertEqual(discovery.candidates("/mini"), [official])

    def test_das_failure_is_not_reported_as_no_official_nano(self):
        result = SimpleNamespace(returncode=1, stderr="DAS unavailable", stdout="")
        with patch.object(part.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "DAS failed"):
                part.Discovery([DATASET]).candidates(MINI)


if __name__ == "__main__":
    unittest.main()
