"""Per-input provenance checks for central MC friends."""

from __future__ import annotations

from collections import Counter, defaultdict
import os
from pathlib import Path

import numpy as np
import ROOT

if __package__:
    from .friend_dbs import (DBSReader, complete_lumis, dataset_from_lfn, file_details,
                             file_rows, lfn, uri)
    from .friend_nano import EVENT_KEYS, KEY_TYPE, official_record, open_nano
    from .mc_friend_scope import catalogue_rows, fallback_sources, matching_scope
else:
    from friend_dbs import (DBSReader, complete_lumis, dataset_from_lfn, file_details,
                             file_rows, lfn, uri)
    from friend_nano import EVENT_KEYS, KEY_TYPE, official_record, open_nano
    from mc_friend_scope import catalogue_rows, fallback_sources, matching_scope


def read_file_keys(path, info, *, mini):
    """Read every physical entry of the registered Mini or Nano file."""
    if not hasattr(ROOT, "nanoTuplesFriend"):
        ROOT.gSystem.Load("libFWCoreFWLite")
        ROOT.FWLiteEnabler.enable()
        header = Path(__file__).resolve().parents[1] / "interface" / "FriendEventKeys.h"
        if not ROOT.gInterpreter.Declare(f'#include "{header}"'):
            raise RuntimeError("Cannot load the MC event identifier reader")
    root, tree = open_nano(path)
    try:
        if root.TestBit(ROOT.TFile.kRecovered) or (info is not None and (
                tree.GetEntries() != info["event_count"] or root.GetSize() != info["file_size"])):
            raise RuntimeError(f"File size or Events count differs from DBS, or ROOT recovered {path}")
        for name in (("EventAuxiliary",) if mini else EVENT_KEYS):
            branch = tree.GetBranch(name)
            if not branch or branch.GetEntries() != tree.GetEntries():
                raise RuntimeError(f"Missing or incomplete {name} branch in {path}")
            tree.AddBranchToCache(name, True)
        tree.StopCacheLearningPhase()
        triples = ROOT.nanoTuplesFriend.eventKeys(tree, mini)
        columns = np.asarray(triples).reshape((-1, 3))
        values = np.empty(len(columns), dtype=KEY_TYPE)
        for i, name in enumerate(EVENT_KEYS):
            values[name] = columns[:, i]
        return values, root.GetUUID().AsString()
    finally:
        root.Close()


def reject_other_parents(dbs, mini, candidates, file_index, values, keep, dropped, redirector,
                         parents_by_nano, plan=None):
    """Exclude other possible Mini sources for uniquely matched Nano entries."""
    by_parent = defaultdict(list)
    source_pool = None
    used_pool = False
    for idx, candidate in enumerate(candidates):
        rows = np.flatnonzero(keep & (file_index == idx))
        if not len(rows):
            continue
        parents = parents_by_nano[candidate["logical_file_name"]]
        if not parents and plan is not None:
            # Only the possible co-parents survived submission-time lumi checks.
            if plan["pool"]:
                parents = {mini, *plan["checks"]}
                used_pool = True
        elif not parents:
            if source_pool is None:
                source_pool = fallback_sources(dbs, mini, candidate["dataset"], parents_by_nano)
            parents = source_pool.keys()
        if mini not in parents or any(not dataset_from_lfn(p).endswith("/MINIAODSIM") for p in parents):
            keep[rows] = False
            dropped["unverified_parents"] += len(rows)
            continue
        for parent in parents - {mini}:
            by_parent[parent].append(rows)

    # Preserve the pre-exclusion counts in NanoTuplesFriendCheck.
    if used_pool:
        parent_count, datasets = plan["pool"]
    else:
        parent_count = len(by_parent)
        datasets = sorted({dataset_from_lfn(p) for p in by_parent} | {dataset_from_lfn(mini)})
    if plan is not None:
        by_parent = {p: by_parent[p] for p in plan["checks"] if p in by_parent}
    if not source_pool:
        details = file_details(dbs, by_parent)
        lumi_lists = file_rows(dbs, "filelumis", details)
    else:
        details = {name: source_pool[name] for name in by_parent if source_pool[name] is not None}
        lumi_lists = catalogue_rows(dbs, "filelumis", details)
    row_lumis = (values["run"].astype(np.uint64) << 32) | values["luminosityBlock"]
    opened = 0
    for parent, groups in sorted(by_parent.items()):
        rows = np.concatenate(groups)
        rows = rows[keep[rows]]
        if not len(rows):
            continue
        info = details.get(parent)
        if info:
            lumis = complete_lumis(lumi_lists[parent], info["event_count"])
            if lumis is not None:
                rows = rows[np.isin(row_lumis[rows], np.asarray(lumis, dtype=np.uint64))]
        if not len(rows):
            continue
        if info and info["is_file_valid"]:
            # Missing/incomplete lumi metadata or a shared lumi: rule out the
            # actual K, including all records in this unsubmitted parent.
            other, _ = read_file_keys(uri(parent, redirector), info, mini=True)
            opened += 1
            rows = rows[np.isin(values[rows], other)]
            dropped["key_in_other_parent"] += len(rows)
        else:
            dropped["unverified_parents"] += len(rows)
        keep[rows] = False
    return parent_count, opened, datasets


def select_mc(values, miniaod, datasets, redirector, expected_events, *, with_entries=False):
    mini = lfn(miniaod)
    proxy = Path(os.environ.get("X509_USER_PROXY") or f"/tmp/x509up_u{os.getuid()}")
    dbs = DBSReader(proxy)
    source = file_details(dbs, [mini]).get(mini)
    if not source or not source["is_file_valid"]:
        raise RuntimeError(f"No valid source Mini in DBS: {mini}")
    raw, source_uuid = read_file_keys(uri(miniaod, redirector), source, mini=True)
    # cmsRun may have processed a prefix or filtered rows. Always count K
    # in the entire original Mini, regardless of its customized output length.
    if expected_events is not None and not len(values) <= expected_events <= len(raw):
        raise RuntimeError("Inconsistent customized, requested or original Mini event count")
    if with_entries:
        physical = np.argsort(raw)
        raw = raw[physical]
    else:
        raw.sort()
    source_count = raw.searchsorted(values, side="right") - raw.searchsorted(values, side="left")
    _, inverse, counts = np.unique(values, return_inverse=True, return_counts=True)
    custom_duplicate = counts[inverse] > 1
    source_rows = np.flatnonzero((source_count == 1) & ~custom_duplicate)
    wanted = values[source_rows]
    dropped = Counter(source_missing=int(np.sum(source_count == 0)),
                      source_duplicate=int(np.sum(source_count > 1)),
                      customized_duplicate=int(np.sum((source_count == 1) & custom_duplicate)))

    token = os.environ.get("NANO_MC_PLAN")
    prepared = None
    if len(wanted) and token and token != "live":
        if __package__:
            from .mc_friend_plan import planned_scope
        else:
            from mc_friend_plan import planned_scope

        def pairs(rows):
            return set(((rows["run"].astype(np.uint64) << 32) | rows["luminosityBlock"]).tolist())

        prepared = planned_scope(token, dbs, source, datasets, pairs(raw), pairs(wanted))
        if prepared is None:
            print("MC friend metadata changed, repeating live DBS checks", flush=True)
    if prepared is None:
        plan = None
        candidates, parent_map, scope_report = (matching_scope(dbs, mini, datasets, wanted)
                                               if len(wanted) else ([], {}, {}))
    else:
        candidates, parent_map, scope_report, plan = prepared
    hits = np.zeros(len(wanted), dtype=np.int64)
    file_index = np.full(len(wanted), -1, dtype=np.int64)
    entry = np.full(len(wanted), -1, dtype=np.int64)
    files = []
    for idx, candidate in enumerate(candidates):
        path = uri(candidate["logical_file_name"], redirector)
        nano, uuid = read_file_keys(path, candidate, mini=False)
        order = np.argsort(nano, kind="stable")
        sorted_keys = nano[order]
        left = sorted_keys.searchsorted(wanted, side="left")
        count = sorted_keys.searchsorted(wanted, side="right") - left
        hits += count
        single = count == 1
        file_index[single] = idx
        entry[single] = order[left[single]]
        files.append((path, uuid, len(nano)))

    keep = hits == 1
    dropped["no_nano_match"] = int(np.sum(hits == 0))
    dropped["multiple_nano_entries"] = int(np.sum(hits > 1))
    parents, opened, sources = reject_other_parents(
        dbs, mini, candidates, file_index, wanted, keep, dropped, redirector, parent_map, plan)

    groups, official = [], []
    for idx, (path, uuid, events) in enumerate(files):
        rows = np.flatnonzero(keep & (file_index == idx))
        rows = rows[np.argsort(entry[rows])]
        groups.append(source_rows[rows])
        official.append(official_record(path, uuid, events, entry[rows]))
    matched = np.concatenate(groups) if groups else np.empty(0, dtype=np.int64)
    if len(matched) + sum(dropped.values()) != len(values):
        raise RuntimeError("Incomplete MC friend event accounting")
    report = {
        "source_datasets": sources, "raw_mini_uuid": source_uuid, "raw_mini_events": len(raw),
        "other_parent_files": parents, "other_parent_events_trees_read": opened,
        "dropped_events": sum(dropped.values()), "dropped_by_reason": dict(dropped), **scope_report,
    }
    if with_entries:
        return matched, official, report, physical[raw.searchsorted(values[matched])]
    return matched, official, report
