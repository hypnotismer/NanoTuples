"""Exercise index ordering, exact physical addresses and data fallback."""

from array import array
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import ROOT

from test_partition_friend_nano import BASE_EVENT, DATASET, MINI, write_full, write_tree
import full_nano_index
import friend_index
import partition_friend_nano as part


def capture(path, numbers, *, corrupt=False):
    f = ROOT.TFile.Open(str(path), "RECREATE")
    f.mkdir("ak15Index").cd()
    tree = ROOT.TTree("AK15Index", "AK15Index")
    run, lumi, event = array("I", [1]), array("I", [2]), array("Q", [0])
    tree.Branch("run", run, "run/i")
    tree.Branch("luminosityBlock", lumi, "luminosityBlock/i")
    tree.Branch("event", event, "event/l")
    sizes, ids = ROOT.std.vector("unsigned int")(), ROOT.std.vector("unsigned int")()
    tree.Branch("AK15Puppi_nConstituents", sizes)
    tree.Branch("AK15Puppi_constituentIdx", ids)
    p4 = [ROOT.std.vector("double")() for _ in range(4)]
    for k, v in zip(("Px", "Py", "Pz", "E"), p4):
        tree.Branch("AK15Puppi_raw" + k, v)
    for x in numbers:
        event[0] = x
        sizes.assign(x % 3, 1)
        ids.assign(x % 3 + int(corrupt), x % 100)
        for v in p4:
            v.assign(x % 3, 1.00000000000001)
        tree.Fill()
    tree.Write()
    f.Close()
    return path


class IndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.full, self.out, self.nano, self.index = [
            Path(tmp.name) / (k + ".root") for k in ("full", "friend", "nano", "capture")]
        self.x = [BASE_EVENT + i for i in range(4)]
        write_full(self.full, self.x)
        capture(self.index, self.x[::-1])

    def produce(self, selected, raw=None):
        write_tree(self.nano, selected)
        f, tree = part.open_nano(self.full)
        original = part.keys(tree)[[2, 3, 0, 1]]
        f.Close()
        with patch.object(part.Discovery, "candidates", return_value=[str(self.nano)]), \
                patch.object(part, "read_file_keys", return_value=(original if raw is None else raw, "mini-uuid")):
            return part.partition(self.full, self.out, miniaod=MINI, official_datasets=[DATASET],
                                  ak15_index=self.index)

    def test_data_order_and_missing(self):
        self.produce([self.x[3], self.x[1]])
        meta = friend_index.inspect_friend(str(self.out))
        self.assertEqual(meta["raw_mini_uuid"], "mini-uuid")
        f = ROOT.TFile.Open(str(self.out))
        for name, positions in [("AK15Index", [1, 3]), ("AK15MissingIndex", [2, 0])]:
            tree = f.Get(name)
            self.assertEqual([int(r.miniEntry) for r in tree], positions)
            for r in tree:
                self.assertEqual(list(r.AK15Puppi_constituentIdx), [int(r.event) % 100] * (int(r.event) % 3))
                self.assertEqual(list(r.AK15Puppi_rawE), [1.00000000000001] * (int(r.event) % 3))
        f.Close()

    def test_no_official_match_still_has_empty_main_index(self):
        self.produce([])
        self.assertEqual(friend_index.inspect_friend(str(self.out))["full_events"], 4)

    def test_capture_mismatch_not_published(self):
        capture(self.index, self.x[1:] + [self.x[2]])
        with self.assertRaisesRegex(RuntimeError, "event keys differ"):
            self.produce(self.x)
        self.assertFalse(self.out.exists())

    def test_inconsistent_daughter_count_not_published(self):
        capture(self.index, self.x, corrupt=True)
        with self.assertRaisesRegex(RuntimeError, "Wrong jet counts"):
            self.produce(self.x)
        self.assertFalse(self.out.exists())

    def test_legacy_friend_cannot_be_retagged(self):
        with self.assertRaisesRegex(RuntimeError, "save-ak15-index"):
            friend_index.validate_indices(None, {"raw_mini_uuid": "existing-uuid"})

    def test_full_private_signal(self):
        mini = "root://site//store/user/test/WZR/1.root"
        f, tree = part.open_nano(self.full)
        branches = {b.GetName() for b in tree.GetListOfBranches()}
        raw = part.keys(tree)[[2, 3, 0, 1]]
        f.Close()
        with patch.object(full_nano_index, "read_file_keys", return_value=(raw, "mini-uuid")) as read:
            full_nano_index.attach(self.full, self.index, mini, "mc", local_mini="local.root")
            read.assert_called_once_with("local.root", None, mini=True)
        report = friend_index.inspect_friend(str(self.full))
        self.assertEqual(report["mode"], "mc")
        self.assertEqual(report["miniaod"], mini)
        self.assertEqual(report["raw_mini_uuid"], "mini-uuid")
        self.assertEqual(report["friend_events"], len(raw))
        self.assertEqual(report["full_events"], 0)
        with ROOT.TFile.Open(str(self.full)) as f:
            self.assertFalse(f.Get("NanoTuplesFriendCheck"))
            self.assertTrue(f.Get("Runs") and f.Get("LuminosityBlocks"))
            self.assertEqual({b.GetName() for b in f.Get("Events").GetListOfBranches()}, branches)
            self.assertEqual([r.miniEntry for r in f.Get("AK15Index")], [2, 3, 0, 1])

    def test_full_rejects_incomplete_signal(self):
        with patch.object(full_nano_index, "read_file_keys", return_value=(np.arange(5), "uuid")):
            with self.assertRaisesRegex(RuntimeError, "event count"):
                full_nano_index.attach(self.full, self.index, "mini.root", "mc")

    def test_ambiguous_sources(self):
        with self.assertRaisesRegex(RuntimeError, "ambiguous"):
            friend_index.positions(np.array([8, 9, 8]), np.array([8]))
        self.assertEqual(friend_index.positions(np.array([8, 9, 8]), np.array([9])).tolist(), [1])
