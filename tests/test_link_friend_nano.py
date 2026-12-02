"""Run in a CMSSW environment: python3 -m unittest discover -s tests -v."""

from array import array
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import ROOT

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import link_friend_nano as link

BASE_EVENT = 2**53


def write_tree(path, events, *, custom=False, mc=False, miniaod=None):
    output = ROOT.TFile.Open(str(path), "RECREATE")
    tree = ROOT.TTree("Events", "Events")
    run, lumi, event = array("I", [1]), array("I", [2]), array("Q", [0])
    tree.Branch("run", run, "run/i")
    tree.Branch("luminosityBlock", lumi, "luminosityBlock/i")
    tree.Branch("event", event, "event/l")
    counts, values = {}, {}
    if custom:
        collections = link.COLLECTIONS if mc else link.COLLECTIONS[:2]
        for collection in collections:
            counts[collection] = array("I", [0])
            tree.Branch("n" + collection, counts[collection], "n" + collection + "/i")
            for field in ("pt", "eta", "phi", "mass"):
                name = collection + "_" + field
                values[name] = array("f", [0] * 8)
                tree.Branch(name, values[name], name + "[n" + collection + "]/F")
        name = "AK15Puppi_inclParTMDV2_xggg_probXggg"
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


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="test_nano_connection_")
        self.path = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def file(self, name, events, **options):
        path = self.path / (name + ".root")
        write_tree(path, events, **options)
        return str(path)

    def run_plan(self, inputs, **options):
        path = self.path / "plan.json"
        path.write_text(json.dumps({"sample": "test", "inputs": inputs}))
        candidates = {item["miniaod"]: item["official_files"] for item in inputs}
        with contextlib.redirect_stdout(io.StringIO()), \
                patch.object(link.Discovery, "candidates", side_effect=candidates.__getitem__):
            return link.connect(path, self.path / "connected", scratch=self.path, **options)

    def item(self, name, events, official, **options):
        miniaod = "/store/mc/" + name + ".root"
        return {"miniaod": miniaod,
                "friend": self.file(name, events, custom=True, miniaod=miniaod, **options),
                "expected_events": len(events), "official_files": official}

    def test_many_to_many_payload_and_loader(self):
        a, b, c, d = [BASE_EVENT + i for i in (1, 2, 3, 4)]
        first = self.file("nano1", [d, a, b])
        second = self.file("nano2", [c])
        one = self.item("mini1", [a, c], [first, second], mc=True)
        two = self.item("mini2", [b, d], [first], mc=True)
        expected = {}
        for item in (one, two):
            source, tree = link.open_remote(item["friend"])
            columns = ROOT.RDataFrame(tree).AsNumpy(list(link.schema(tree)))
            for row, event in enumerate(columns["event"]):
                expected[int(event)] = {name: value[row] if name in link.EVENT_KEYS or name.startswith("n")
                                       else list(value[row]) for name, value in columns.items()}
            source.Close()
        result = self.run_plan([one, two])
        self.assertEqual(result["checked_events"], 4)
        self.assertFalse(result["partial"])
        for pair in result["pairs"]:
            source, tree = link.open_remote(str(self.path / "connected" / pair["friend"]))
            names = list(expected[a])
            columns = ROOT.RDataFrame(tree).AsNumpy(names + ["hasAK15Friend"])
            for row, event in enumerate(columns["event"]):
                self.assertTrue(columns["hasAK15Friend"][row])
                for name in names:
                    value = columns[name][row]
                    if name not in link.EVENT_KEYS and not name.startswith("n"):
                        value = list(value)
                    self.assertEqual(value, expected[int(event)][name], name)
            self.assertEqual(str(source.Get("tag").GetString()), "test-nano")
            self.assertFalse(source.Get("MetaData"))
            self.assertFalse(source.Get("ParameterSets"))
            source.Get("Runs").GetEntry(0)
            self.assertEqual(source.Get("Runs").testSum, 123)
            source.Close()
        connected = link.load_connected(self.path / "connected/connections.json")
        self.assertEqual(connected.dataframe().Count().GetValue(), 4)
        self.assertEqual(set(connected.dataframe().AsNumpy(["event"])["event"]), {a, b, c, d})
        self.assertGreater(connected.dataframe().Filter("ak15.nAK15Puppi == 0").Count().GetValue(), 0)

    def test_partial_is_explicit_and_missing_is_distinct_from_zero_jets(self):
        zero = BASE_EVENT + 1  # divisible by three: a valid zero-jet event
        nano = self.file("nano", [zero, zero + 1])
        item = self.item("mini", [zero], [nano])
        with self.assertRaisesRegex(RuntimeError, "Incomplete official Nano coverage"):
            self.run_plan([item])
        self.assertFalse((self.path / "connected").exists())
        result = self.run_plan([item], allow_partial=True)
        self.assertTrue(result["partial"])
        connected = link.load_connected(self.path / "connected/connections.json")
        self.assertEqual(connected.dataframe().Count().GetValue(), 1)
        self.assertEqual(connected.dataframe().Filter("ak15.nAK15Puppi == 0").Count().GetValue(), 1)
        self.assertEqual(ROOT.RDataFrame(connected.nano).Filter("!ak15.hasAK15Friend").Count().GetValue(), 1)

    def test_missing_event_aborts_without_catalog(self):
        nano = self.file("nano", [BASE_EVENT + 2])
        with self.assertRaisesRegex(RuntimeError, "1 missing"):
            self.run_plan([self.item("mini", [BASE_EVENT + 1], [nano])])
        self.assertFalse((self.path / "connected").exists())
        self.assertFalse(list(self.path.glob("nano_keys_*")))
        self.assertFalse(list(self.path.glob("nano_connections_*")))

    def test_ambiguous_nano_match_aborts(self):
        events = [BASE_EVENT + 1]
        nanos = [self.file("nano1", events), self.file("nano2", events)]
        with self.assertRaisesRegex(RuntimeError, "1 multiply matched"):
            self.run_plan([self.item("mini", events, nanos)])

    def test_two_friends_for_one_official_event_aborts(self):
        events = [BASE_EVENT + 1]
        nano = self.file("nano", events)
        with self.assertRaisesRegex(RuntimeError, "More than one friend"):
            self.run_plan([self.item("mini1", events, [nano]), self.item("mini2", events, [nano])])

    def test_duplicate_identifiers_aborts(self):
        events = [BASE_EVENT + 1, BASE_EVENT + 1]
        nano = self.file("nano", [BASE_EVENT + 1])
        with self.assertRaisesRegex(RuntimeError, "Duplicate event identifiers"):
            self.run_plan([self.item("mini", events, [nano])])

    def test_wrong_production_count_aborts(self):
        events = [BASE_EVENT + 1]
        nano = self.file("nano", events)
        item = self.item("mini", events, [nano])
        item["expected_events"] = 2
        with self.assertRaisesRegex(RuntimeError, "event count differs"):
            self.run_plan([item])

    def test_existing_connection_is_preserved(self):
        destination = self.path / "connected"
        destination.mkdir()
        (destination / "sentinel").write_text("keep")
        nano = self.file("nano", [BASE_EVENT + 1])
        with self.assertRaises(FileExistsError):
            self.run_plan([self.item("mini", [BASE_EVENT + 1], [nano])])
        self.assertEqual((destination / "sentinel").read_text(), "keep")

    def test_wrong_source_provenance_aborts(self):
        events = [BASE_EVENT + 1]
        nano = self.file("nano", events)
        item = self.item("mini", events, [nano])
        item["miniaod"] = "/store/mc/some_other_mini.root"
        with self.assertRaisesRegex(RuntimeError, "provenance differs"):
            self.run_plan([item])

    def test_different_friend_schemas_aborts(self):
        events = [BASE_EVENT + 1, BASE_EVENT + 2]
        nano = self.file("nano", events)
        with self.assertRaisesRegex(RuntimeError, "schemas differ"):
            self.run_plan([self.item("mini1", events[:1], [nano]),
                           self.item("mini2", events[1:], [nano], mc=True)])

    def test_loader_checks_paired_metadata(self):
        events = [BASE_EVENT + 1]
        nano = self.file("nano", events)
        self.run_plan([self.item("mini", events, [nano])])
        catalog = self.path / "connected/connections.json"
        data = json.loads(catalog.read_text())
        data["pairs"][0]["nano_uuid"] = "wrong-file"
        catalog.write_text(json.dumps(data))
        with self.assertRaisesRegex(RuntimeError, "metadata differs"):
            link.load_connected(catalog)

    def test_invalid_dbs_file_is_rejected_and_metadata_is_cached(self):
        discovery = link.Discovery([])
        path = "/store/data/nano.root"
        result = SimpleNamespace(returncode=0, stderr="", stdout=json.dumps([
            {"file": [{"name": path, "is_file_valid": 0}]}]))
        with patch.object(link.subprocess, "run", return_value=result) as query:
            self.assertFalse(discovery.valid(path))
            self.assertFalse(discovery.valid(path))
            self.assertEqual(query.call_count, 1)

    def test_discovery_uses_shared_aod_parent_and_excludes_other_campaigns(self):
        dataset = "/EGamma0/Run2024C-MINIv6NANOv15-v1/NANOAOD"
        official = "/store/data/Run2024C/EGamma0/NANOAOD/MINIv6NANOv15-v1/1/n.root"
        derived = "/store/data/Run2024C/EGamma0/NANOAOD/BTVNANOv15-v1/1/b.root"
        discovery = link.Discovery([dataset])
        def query(relation, path):
            if path == "/mini":
                return [derived] if relation == "child" else ["/store/data/AOD/parent.root"]
            return [derived, official]
        with patch.object(discovery, "query", side_effect=query), patch.object(discovery, "valid", return_value=True):
            self.assertEqual(discovery.candidates("/mini"), [official])


if __name__ == "__main__":
    unittest.main()
