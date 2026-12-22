"""Exercise the MC production entry point with physical EDM and Nano entries."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ROOT

from test_partition_friend_nano import BASE_EVENT, write_full, write_tree
import friend_dbs
import mc_friend
from mc_friend_plan import build_plans, planned_scope
import partition_friend_nano as part


MINI_DIR = "/store/mc/SummerMiniAODv6/TT/MINIAODSIM/Test-v2/0000/"
NANO_DIR = "/store/mc/SummerNanoAODv15/TT/NANOAODSIM/150X_test-v3/0000/"
A, B, C = [MINI_DIR + letter + ".root" for letter in "ABC"]
N1, N2 = [NANO_DIR + letter + ".root" for letter in "XY"]
TARGET = friend_dbs.dataset_from_lfn(N1)


class Catalogue:
    def __init__(self):
        self.records = {}
        self.children = []
        self.parents = {}
        self.lumis = {}
        self.targets = [TARGET]
        self.source_datasets = [friend_dbs.dataset_from_lfn(A)]
        self.queries = []

    def get(self, api, **params):
        self.queries.append((api, params))
        names = params.get("logical_file_name")
        if api == "datasetchildren":
            return [{"child_dataset": target} for target in self.targets]
        if api in ("filesummaries", "blocksummaries"):
            records = [r for r in self.records.values() if r["dataset"] == params["dataset"]
                       and (api == "blocksummaries" or r["is_file_valid"])]
            return [dict(num_file=len(records), num_event=sum(r["event_count"] for r in records),
                         file_size=sum(r["file_size"] for r in records), num_lumi=len(records), max_ldate=1)]
        if api == "filechildren" and (names == A or isinstance(names, list) or "block_name" in params):
            return [{"logical_file_name": A, "child_logical_file_name": path} for path in self.children]
        if api == "datasetparents":
            return [{"parent_dataset": name} for name in self.source_datasets]
        if api == "fileparents":
            selected = [name for name, row in self.records.items()
                        if row["block_name"] == params["block_name"]] if "block_name" in params else names
            return [{"logical_file_name": n, "parent_logical_file_name": parent}
                    for n in selected for parent in self.parents.get(n, [])]
        if api == "files" and "dataset" in params:
            return [r for r in self.records.values() if r["dataset"] == params["dataset"]
                    and (not params["validFileOnly"] or r["is_file_valid"])]
        if api == "files" and params["validFileOnly"] == 0:
            return [self.records[name] for name in names if name in self.records]
        if api == "filelumis" and params["validFileOnly"] == 0:
            if "block_name" in params:
                names = [n for n, r in self.records.items() if r["block_name"] == params["block_name"]]
            return [{"logical_file_name": n, **r} for n in names for r in self.lumis.get(n, [])]
        raise AssertionError((api, params))


def lumi(run, section, count):
    return {"run_num": run, "lumi_section_num": section, "event_count": count}


class MCFriendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ROOT.gSystem.Load("libFWCoreFWLite")
        ROOT.FWLiteEnabler.enable()
        ROOT.gInterpreter.Declare('#include "DataFormats/Provenance/interface/EventAuxiliary.h"')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.custom = self.directory / "custom.root"
        self.output = self.directory / "friend.root"
        self.db = Catalogue()
        db_patch = patch.object(mc_friend, "DBSReader", return_value=self.db)
        uri_patch = patch.object(mc_friend, "uri", side_effect=lambda lfn, _: str(self.path(lfn)))
        db_patch.start()
        uri_patch.start()
        self.addCleanup(db_patch.stop)
        self.addCleanup(uri_patch.stop)

    def path(self, lfn):
        return self.directory / Path(lfn).name

    def register(self, lfn, count, valid=1):
        self.db.records[lfn] = {"logical_file_name": lfn, "event_count": count,
                                "is_file_valid": valid, "dataset": friend_dbs.dataset_from_lfn(lfn),
                                "file_size": self.path(lfn).stat().st_size,
                                "block_name": friend_dbs.dataset_from_lfn(lfn) + "#block"}

    def mini(self, name, numbers, *, run=1, section=2, valid=1):
        f = ROOT.TFile.Open(str(self.path(name)), "RECREATE")
        tree = ROOT.TTree("Events", "Events")
        aux = ROOT.edm.EventAuxiliary()
        tree.Branch("EventAuxiliary", aux)
        for value in numbers:
            aux.id().__assign__(ROOT.edm.EventID(run, section, value))
            tree.Fill()
        tree.Write()
        f.Close()
        self.register(name, len(numbers), valid)
        self.db.lumis[name] = [lumi(run, section, len(numbers))]

    def nano(self, name, numbers, parents, *, run=1, section=2):
        write_tree(self.path(name), numbers, run_number=run, lumi_number=section)
        self.register(name, len(numbers))
        self.db.lumis[name] = [lumi(run, section, len(numbers))] if numbers else []
        self.db.children.append(name)
        self.db.parents[name] = parents

    def produce(self, numbers, **options):
        write_full(self.custom, numbers)
        return part.partition(self.custom, self.output, miniaod=A, official_datasets=[TARGET], **options)

    def check_output(self, result, numbers):
        root, tree = part.open_nano(self.output)
        try:
            self.assertFalse(root.Get("MissingEvents"))
            self.assertFalse(tree.GetBranch("PFMET_pt"))
            self.assertTrue(tree.GetBranch("AK15Puppi_inclParTMDV2_xggg_probXggg"))
            self.assertEqual(list(map(int, part.keys(tree)["event"])), numbers)
            self.assertEqual(result, json.loads(str(root.Get(part.METADATA).GetString())))
            self.assertEqual(result["friend_events"] + result["dropped_events"], result["events"])
            self.assertEqual(result["full_events"], 0)
            from_map = []
            for file in result["official_files"]:
                ref, events = part.open_nano(file["uri"])
                try:
                    self.assertEqual(ref.GetUUID().AsString(), file["uuid"])
                    for start, stop in file["ranges"]:
                        for index in range(start, stop):
                            events.GetEntry(index)
                            from_map.append(int(events.event))
                finally:
                    ref.Close()
            self.assertEqual(from_map, numbers)
        finally:
            root.Close()

    def test_index_uses_original_entry_after_mc_rejection_and_sort(self):
        from test_friend_index import capture
        self.mini(A, [8, 1, 4, 1, 9])
        self.nano(N1, [4, 1, 8], [A])
        captured = capture(self.directory / "capture.root", [1, 9, 4, 8])
        result = self.produce([8, 9, 1, 4], ak15_index=captured)
        self.check_output(result, [4, 8])
        f = ROOT.TFile.Open(str(self.output))
        self.assertEqual([int(r.miniEntry) for r in f.Get("AK15Index")], [2, 0])
        self.assertFalse(f.Get("AK15MissingIndex"))
        f.Close()

    def test_filtered_source_and_duplicates_within_and_across_nanos(self):
        x = [BASE_EVENT + i for i in range(12)]
        self.mini(A, x[:9] + [x[1]])  # The duplicate is outside the customized prefix.
        self.nano(N1, [x[2], x[3], x[3], x[0], x[1], x[4]], [A])
        self.nano(N2, [x[6], x[4], x[8], x[7]], [A])
        custom = [x[0], x[1], x[2], x[3], x[4], x[5], x[6], x[6], x[9]]
        result = self.produce(custom, expected_events=10)
        self.assertEqual(result["raw_mini_events"], 10)
        self.assertEqual(result["dropped_by_reason"],
                         dict(source_missing=1, source_duplicate=1, customized_duplicate=2,
                              no_nano_match=1, multiple_nano_entries=2))
        self.check_output(result, [x[2], x[0]])

    def test_all_coparents_even_unsubmitted_and_shortcut_disjoint_run_lumi(self):
        self.mini(A, [1, 2, 3, 4])
        self.mini(B, [2, 99])  # Shares (1,2), but only K=2.
        self.mini(C, [1], run=3, section=2, valid=0)
        self.path(C).unlink()  # Cannot be opened; its complete lumi list excludes it.
        self.nano(N1, [2, 4], [A, B, C])
        self.nano(N2, [3, 1], [A, B])
        result = self.produce([1, 2, 3, 4])
        self.assertEqual(result["other_parent_files"], 2)
        self.assertEqual(result["other_parent_events_trees_read"], 1)
        self.assertEqual(result["dropped_by_reason"]["key_in_other_parent"], 1)
        self.check_output(result, [4, 3, 1])

    def test_incomplete_metadata_cannot_exclude_other_parent(self):
        self.mini(A, [1, 2])
        self.mini(B, [2, 5])
        self.nano(N1, [1, 2], [A, B])
        for bad in [[], [lumi(8, 8, 1)], [lumi(8, 8, 1)] * 2, [lumi(8, 8, None)]]:
            with self.subTest(lumis=bad):
                self.db.lumis[B] = bad
                result = self.produce([1, 2])
                self.assertEqual(result["other_parent_events_trees_read"], 1)
                self.check_output(result, [1])
        self.db.records[B]["is_file_valid"] = 0
        result = self.produce([1, 2])
        self.assertEqual(result["dropped_by_reason"]["unverified_parents"], 2)
        self.check_output(result, [])

    def test_missing_or_non_direct_parents_only_drop_their_rows(self):
        self.mini(A, [1, 2])
        self.nano(N1, [1], [A])
        self.nano(N2, [2], [])
        for parents in ([B], [A, "/store/mc/a/b/AODSIM/v/0/x.root"], [A, B]):
            with self.subTest(parents=parents):
                self.db.parents[N2] = parents
                result = self.produce([1, 2])
                self.assertEqual(result["dropped_by_reason"]["unverified_parents"], 1)
                self.check_output(result, [1])
        self.db.targets.clear()
        result = self.produce([1, 2])
        self.check_output(result, [])
        self.assertEqual(result["official_files"], [])

    def test_dataset_scope_recovers_missing_edges_and_excludes_unsubmitted_minis(self):
        self.mini(A, [1, 2, 3])
        self.mini(B, [2, 99])
        self.mini(C, [1], run=3, section=2, valid=0)
        self.path(C).unlink()
        self.nano(N1, [1, 2, 3], [])
        self.db.children.clear()  # Both directions of the file lineage are absent.
        result = self.produce([1, 2, 3])
        self.assertEqual(result["matching_scope"], "dataset_parent_lumis")
        self.assertEqual(result["nano_files_without_parents"], 1)
        self.assertEqual(result["other_parent_events_trees_read"], 1)
        self.assertEqual(result["dropped_by_reason"]["key_in_other_parent"], 1)
        self.check_output(result, [1, 3])

    def test_disjoint_orphan_only_queries_its_own_nano_lumis(self):
        self.mini(A, [1, 2])
        self.mini(B, [1, 2])  # Not a parent of N1, even though it has identical keys.
        self.nano(N1, [1, 2], [A])
        self.nano(N2, [1], [], section=7)
        self.db.records[N2]["block_name"] += "-other"
        self.path(N2).unlink()
        self.path(B).unlink()
        self.db.lumis[N1] = [lumi(1, 7, 2)]  # Direct file parents take precedence.
        result = self.produce([1, 2])
        self.assertEqual(result["matching_scope"], "direct_file_parents")
        self.assertEqual(result["fallback_nano_candidates"], 0)
        self.assertEqual([p["logical_file_name"] for a, p in self.db.queries if a == "fileparents"],
                         [[N1, N2]])
        self.assertEqual(result["other_parent_files"], 0)
        self.assertEqual([p["logical_file_name"] for a, p in self.db.queries if a == "filelumis"],
                         [[N2]])
        self.assertFalse(any(a == "datasetparents" or
                             (a == "files" and p.get("dataset") == friend_dbs.dataset_from_lfn(A))
                             for a, p in self.db.queries))
        self.check_output(result, [1, 2])

    def test_mixed_candidates_check_only_their_own_possible_sources(self):
        self.mini(A, [1, 2, 3, 4])
        self.mini(B, [1, 3])  # Can only contribute the duplicate 3 to N2.
        self.mini(C, [2])     # A registered co-parent of N1.
        self.nano(N1, [1, 2], [A, C])
        self.nano(N2, [3, 4], [])
        self.db.children.remove(N2)
        result = self.produce([1, 2, 3, 4])
        self.assertEqual(result["matching_scope"], "mixed")
        self.assertEqual(result["fallback_nano_candidates"], 1)
        self.assertEqual(result["dropped_by_reason"]["key_in_other_parent"], 2)
        self.assertEqual(result["other_parent_events_trees_read"], 2)
        self.assertEqual(sum(a == "datasetparents" for a, _ in self.db.queries), 1)
        self.check_output(result, [1, 4])

    def test_bad_dataset_lineage_only_drops_orphan_matches(self):
        self.mini(A, [1, 2])
        self.nano(N1, [1], [A])
        self.nano(N2, [2], [])
        self.db.source_datasets.append("/TT/Test-v2/AODSIM")
        result = self.produce([1, 2])
        self.assertEqual(result["dropped_by_reason"]["unverified_parents"], 1)
        self.check_output(result, [1])

    def test_conflicting_nonempty_parents_cannot_use_dataset_fallback(self):
        self.mini(A, [1, 2])
        self.mini(B, [99])
        self.nano(N1, [1], [B])  # filechildren(A) also lists N1, but N1 excludes A.
        self.nano(N2, [2], [])
        result = self.produce([1, 2])
        self.assertEqual(result["dropped_by_reason"]["unverified_parents"], 1)
        self.check_output(result, [2])

    def test_partial_lineage_cannot_hide_a_second_nano_match(self):
        self.mini(A, [1, 2, 3])
        self.nano(N1, [1, 2, 3], [A])
        self.nano(N2, [2], [])
        self.db.children.remove(N2)
        result = self.produce([1, 2, 3])
        self.assertEqual(result["dropped_by_reason"]["multiple_nano_entries"], 1)
        self.assertFalse(any(api == "datasetparents" for api, _ in self.db.queries))
        self.check_output(result, [1, 3])

    def test_incomplete_nano_lumis_require_reading_its_entries(self):
        self.mini(A, [1, 2])
        self.nano(N1, [1], [A])
        self.nano(N2, [2], [])
        self.db.lumis[N2] = [lumi(8, 8, 2)]  # Inconsistent total, must not exclude the file.
        result = self.produce([1, 2])
        self.check_output(result, [1, 2])
        self.db.lumis[N2] = [lumi(8, 8, 1)]
        self.path(N2).unlink()  # Complete disjoint metadata safely excludes the file.
        result = self.produce([1, 2])
        self.check_output(result, [1])

    def test_nano_lumi_enumerations_can_omit_per_lumi_event_counts(self):
        self.mini(A, [1, 2])
        self.nano(N1, [1, 2], [A])
        self.nano(N2, [1], [], run=9, section=7)
        self.path(N2).unlink()
        for count in (None, 0):
            with self.subTest(event_count=count):
                self.db.lumis[N1] = [lumi(1, 2, count)]
                self.db.lumis[N2] = [lumi(9, 7, count)]
                result = self.produce([1, 2])
                self.assertEqual(len(result["official_files"]), 1)
                self.check_output(result, [1, 2])

    def test_dataset_scope_invalid_overlapping_mini_is_unknown(self):
        self.mini(A, [1, 2])
        self.mini(B, [2], valid=0)
        self.nano(N1, [1, 2], [])
        result = self.produce([1, 2])
        self.assertEqual(result["dropped_by_reason"]["unverified_parents"], 2)
        self.check_output(result, [])

    def compare_plan(self, numbers):
        old = self.produce(numbers)
        plan = build_plans(self.db, TARGET, [A])[A]
        self.assertTrue(plan.startswith("v1."))
        self.db.queries.clear()
        with patch.dict(os.environ, NANO_MC_PLAN=plan):
            new = self.produce(numbers)
        # produce() rewrites the local customized input with a fresh UUID.
        self.assertEqual(new, {**old, "source_uuid": new["source_uuid"]})
        self.assertFalse(any(api in ("fileparents", "filechildren", "datasetparents", "datasetchildren")
                             for api, _ in self.db.queries))
        return new

    def test_plan_omits_disjoint_unsubmitted_minis_in_both_modes(self):
        self.mini(A, [1, 2])
        self.mini(B, [1], section=3, valid=0)
        self.path(B).unlink()
        for parents in ([A, B], []):
            self.nano(N1, [2, 1], parents)
            result = self.compare_plan([1, 2])
            self.assertEqual(result["other_parent_files"], 1)
            self.assertFalse(any(a == "filelumis" for a, p in self.db.queries))
            self.check_output(result, [2, 1])

    def test_plan_mixed_overlaps_and_ambiguous_hits(self):
        self.mini(A, [1, 2, 3, 4, 5, 6, 6])
        self.mini(B, [1, 3])
        self.mini(C, [2])
        self.nano(N1, [1, 2, 5, 6], [A, C])
        self.nano(N2, [3, 4, 5], [])
        self.db.children.remove(N2)
        self.db.lumis[B] = []  # Unsubmitted and incomplete, must still read B.
        result = self.compare_plan([1, 2, 3, 4, 5, 6])
        self.assertEqual(result["other_parent_events_trees_read"], 2)
        self.assertEqual(result["dropped_by_reason"]["multiple_nano_entries"], 1)
        self.check_output(result, [1, 4])

    def test_plan_invalid_parent_and_missing_nano_lumis(self):
        self.mini(A, [1, 2])
        self.mini(B, [2], valid=0)
        self.nano(N1, [1], [A])
        self.nano(N2, [2], [])
        self.db.lumis[N2] = []
        self.check_output(self.compare_plan([1, 2]), [1])
        self.db.source_datasets.clear()
        self.check_output(self.compare_plan([1, 2]), [1])

    def test_incomplete_source_or_changed_inventory_uses_live_checks(self):
        self.mini(A, [1])
        self.nano(N1, [1], [A])
        plan = build_plans(self.db, TARGET, [A])[A]
        self.nano(N2, [1], [])
        self.db.queries.clear()
        with patch.dict(os.environ, NANO_MC_PLAN=plan):
            self.check_output(self.produce([1]), [])
        self.assertTrue(any(a == "fileparents" for a, p in self.db.queries))
        self.db.lumis[A] = []
        self.assertEqual(build_plans(self.db, TARGET, [A])[A], "live")

    def test_mismatched_source_lumis_or_changed_nano_identity_rechecks_live(self):
        self.mini(A, [1, 2])
        self.nano(N1, [1, 2], [])
        for changed in ("lumis", "identity"):
            with self.subTest(changed=changed):
                self.db.lumis[A] = [lumi(1, 9 if changed == "lumis" else 2, 2)]
                plan = build_plans(self.db, TARGET, [A])[A]
                if changed == "identity":
                    self.db.records[N1]["adler32"] = "updated"
                self.db.queries.clear()
                with patch.dict(os.environ, NANO_MC_PLAN=plan):
                    self.check_output(self.produce([1, 2]), [1, 2])
                self.assertTrue(any(a == "fileparents" for a, p in self.db.queries))

    def test_filtered_plan_rechecks_wanted_lumis_and_preserves_duplicate_detection(self):
        self.mini(A, [1, 2])
        self.nano(N1, [1, 2], [A])
        self.nano(N2, [2], [])
        self.db.lumis[A] = [lumi(1, 2, 1), lumi(1, 3, 1)]
        plan = build_plans(self.db, TARGET, [A])[A]
        first, second = (1 << 32) | 2, (1 << 32) | 3
        for wanted, expected in [({second}, [N1]), ({first}, [N1, N2])]:
            candidates, _, _, _ = planned_scope(plan, self.db, self.db.records[A], [TARGET],
                                                 {first, second}, wanted)
            self.assertEqual([r["logical_file_name"] for r in candidates], expected)
        self.db.lumis[A] = [lumi(1, 2, 2)]
        result = self.compare_plan([1, 2])
        self.assertEqual(result["dropped_by_reason"]["multiple_nano_entries"], 1)
        self.check_output(result, [1])

    def test_plan_retains_unlisted_historical_parent(self):
        self.mini(A, [1, 2])
        self.nano(N1, [1], [A, B])  # B has no current DBS file row.
        self.nano(N2, [2], [])
        self.check_output(self.compare_plan([1, 2]), [])

    def test_source_block_summary_catches_omitted_invalid_mini(self):
        self.mini(A, [1])
        self.mini(B, [1], valid=0)
        self.nano(N1, [1], [])
        lookup = self.db.get

        def only_valid(api, **params):
            rows = lookup(api, **params)
            if api == "files" and params.get("dataset") == friend_dbs.dataset_from_lfn(A):
                return [row for row in rows if row["is_file_valid"]]
            return rows

        with patch.object(self.db, "get", side_effect=only_valid):
            with self.assertRaisesRegex(RuntimeError, "Incomplete or changed"):
                build_plans(self.db, TARGET, [A])

    def test_plan_rejects_partial_inventory_and_propagates_dbs_errors(self):
        self.mini(A, [1])
        self.nano(N1, [1], [A])
        plan = build_plans(self.db, TARGET, [A])[A]
        lookup = self.db.get

        def incomplete(api, **kwargs):
            if api == "files" and "dataset" in kwargs:
                return []
            return lookup(api, **kwargs)

        with patch.object(self.db, "get", side_effect=incomplete):
            with self.assertRaisesRegex(RuntimeError, "Incomplete or changed"):
                build_plans(self.db, TARGET, [A])

        def failed(api, **kwargs):
            if api == "filesummaries":
                raise RuntimeError("DBS unavailable")
            return lookup(api, **kwargs)

        with patch.dict(os.environ, NANO_MC_PLAN=plan), patch.object(self.db, "get", side_effect=failed):
            with self.assertRaisesRegex(RuntimeError, "DBS unavailable"):
                self.produce([1])
            self.assertFalse(self.output.exists())

    def test_empty_valid_nano_or_only_invalid_child(self):
        self.mini(A, [1, 2])
        self.nano(N1, [], [A])
        self.nano(N2, [1, 2], [A])
        self.db.records[N2]["is_file_valid"] = 0
        result = self.produce([1, 2])
        self.assertEqual(len(result["official_files"]), 1)
        self.assertEqual(result["dropped_by_reason"]["no_nano_match"], 2)
        self.check_output(result, [])

    def test_unread_valid_file_or_failed_dbs_does_not_publish(self):
        self.mini(A, [1])
        self.mini(B, [1])
        self.nano(N1, [1], [A, B])
        for name in (B, N1, A):
            self.db.records[name]["event_count"] += 1
            with self.assertRaisesRegex(RuntimeError, "differs from DBS"):
                self.produce([1])
            self.assertFalse(self.output.exists())
            self.db.records[name]["event_count"] -= 1
        with patch.object(self.db, "get", side_effect=RuntimeError("DBS unavailable")):
            with self.assertRaisesRegex(RuntimeError, "DBS unavailable"):
                self.produce([1])
        self.assertFalse(self.output.exists())
