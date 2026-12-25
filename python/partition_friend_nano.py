#!/usr/bin/env python3
"""Write verified AK15 friend rows and preserve unmatched data rows in full."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

import numpy as np
import ROOT

try:
    from .friend_dbs import dataset_from_lfn as official_dataset, lfn, uri
    from .friend_nano import keys, official_record, open_nano, selected_branches
    from .mc_friend import read_file_keys, select_mc
    from .friend_index import INDEX_VERSION, positions, validate_indices, write_indices
except ImportError:
    from friend_dbs import dataset_from_lfn as official_dataset, lfn, uri
    from friend_nano import keys, official_record, open_nano, selected_branches
    from mc_friend import read_file_keys, select_mc
    from friend_index import INDEX_VERSION, positions, validate_indices, write_indices

ROOT.PyConfig.IgnoreCommandLineOptions = True

FORMAT = "NanoTuples-mapped-friend-v2"
MISSING_TREE = "MissingEvents"
METADATA = "NanoTuplesFriendCheck"


class NoOfficialNano(RuntimeError):
    """Discovery succeeded, but the requested campaign has no valid candidate."""


class Discovery:
    def __init__(self, datasets: list[str]):
        self.datasets = set(datasets)
        self.cache = {}

    def query(self, relation: str, path: str) -> list[str]:
        key = (relation, lfn(path))
        if key not in self.cache:
            query = f"{relation} file={key[1]} instance=prod/global"
            result = subprocess.run(
                ["dasgoclient", "-query", query, "-json", "-limit=0"],
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode:
                raise RuntimeError(f"DAS failed for {query}: {result.stderr or result.stdout}")
            rows = json.loads(result.stdout)
            if not isinstance(rows, list):
                raise RuntimeError(f"Unexpected DAS response for {query}")
            self.cache[key] = sorted({
                item["name"] for row in rows for item in row.get(relation, [])
                if isinstance(item, dict) and "name" in item
            })
        return self.cache[key]

    def valid(self, path: str) -> bool:
        key = ("valid", path)
        if key not in self.cache:
            query = f"file={path} instance=prod/global"
            result = subprocess.run(
                ["dasgoclient", "-query", query, "-json", "-limit=0"],
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode:
                raise RuntimeError(f"DAS failed for {query}: {result.stderr or result.stdout}")
            rows = json.loads(result.stdout)
            if not isinstance(rows, list):
                raise RuntimeError(f"Unexpected DAS response for {query}")
            records = [item for row in rows for item in row.get("file", [])
                       if item.get("name") == path]
            if not records:
                raise RuntimeError(f"No DBS file metadata for {path}")
            self.cache[key] = all(item.get("is_file_valid") == 1 and
                                  item.get("dataset") in self.datasets for item in records)
        return self.cache[key]

    def candidates(self, miniaod: str) -> list[str]:
        def keep(paths):
            return {path for path in paths if official_dataset(path) in self.datasets}
        found = keep(self.query("child", miniaod))
        if not found:
            for parent in self.query("parent", miniaod):
                if "/AOD/" in parent or "/AODSIM/" in parent:
                    found.update(keep(self.query("child", parent)))
        if not found:
            raise NoOfficialNano(f"No official Nano in {sorted(self.datasets)} for {miniaod}")
        found = sorted(path for path in found if self.valid(path))
        if not found:
            raise NoOfficialNano(f"No valid official Nano for {miniaod}")
        return found


def unique_order(values: np.ndarray, label: str) -> np.ndarray:
    order = np.argsort(values, kind="stable")
    sorted_values = values[order]
    if len(values) > 1 and np.any(sorted_values[1:] == sorted_values[:-1]):
        raise RuntimeError(f"Duplicate event identifiers in {label}")
    return order


def selected_mini_keys(raw: np.ndarray, lumi_ranges: str) -> np.ndarray:
    """Apply the worker's inclusive run:lumi ranges to MiniAOD EventAuxiliary."""
    starts, stops = [], []
    for interval in lumi_ranges.split("+"):
        bounds = re.fullmatch(r"([0-9]+):([0-9]+)-([0-9]+):([0-9]+)", interval)
        if not bounds:
            raise ValueError(f"Invalid lumi range {interval!r}")
        run, lumi, end_run, end_lumi = map(int, bounds.groups())
        if (not all(0 < n <= 0xffffffff for n in (run, lumi, end_run, end_lumi))
                or (run, lumi) > (end_run, end_lumi)):
            raise ValueError(f"Invalid lumi range {interval!r}")
        starts.append((run << 32) | lumi)
        stops.append((end_run << 32) | end_lumi)
    # Count ranges started and not yet ended, including overlaps and both endpoints.
    pairs = (raw["run"].astype(np.uint64) << 32) | raw["luminosityBlock"]
    started = np.searchsorted(np.array(sorted(starts), dtype=np.uint64), pairs, side="right")
    ended = np.searchsorted(np.array(sorted(stops), dtype=np.uint64), pairs, side="left")
    return raw[started > ended]


def match(values: np.ndarray, sorted_values: np.ndarray, order: np.ndarray):
    positions = np.searchsorted(sorted_values, values)
    valid = positions < len(sorted_values)
    valid[valid] = sorted_values[positions[valid]] == values[valid]
    return np.flatnonzero(valid), order[positions[valid]]


def open_remote(path: str):
    source = ROOT.TFile.Open(path, "READ")
    if not source or source.IsZombie():
        raise RuntimeError(f"Cannot open NanoAOD: {path}")
    tree = source.Get("Events")
    if not tree or not tree.InheritsFrom("TTree"):
        source.Close()
        raise RuntimeError(f"NanoAOD has no Events tree: {path}")
    return source, tree


def copy_rows(tree, output, name, entries, branches=None):
    """Copy exact entry numbers, preserving integer IDs and selected payload."""
    tree.SetBranchStatus("*", int(branches is None))
    for branch in branches or []:
        tree.SetBranchStatus(branch, 1)
    output.cd()
    if len(entries) == tree.GetEntries() and np.all(entries == np.arange(len(entries))):
        copied = tree.CloneTree(-1, "fast")
    else:
        copied = tree.CloneTree(0)
        copied.SetName(name)
        if len(entries):
            if not hasattr(ROOT, "NanoTuplesCopyRows"):
                if not ROOT.gInterpreter.Declare("""
                    void NanoTuplesCopyRows(TTree& input, TTree& output,
                                            const std::int64_t* entries, size_t count) {
                        for (size_t i = 0; i < count; ++i) {
                            if (input.GetEntry(entries[i]) <= 0 || output.Fill() <= 0)
                                throw std::runtime_error("Cannot copy selected Nano entry");
                        }
                    }
                """):
                    raise RuntimeError("Cannot load ROOT entry copier")
            ROOT.NanoTuplesCopyRows(tree, copied, np.ascontiguousarray(entries, dtype=np.int64), len(entries))
    copied.SetName(name)
    if copied.GetEntries() != len(entries) or copied.Write() <= 0:
        raise RuntimeError(f"Incomplete {name} output")
    return copied


def select_data(values, miniaod, official_datasets, redirector):
    discovery = Discovery(official_datasets)
    try:
        paths = discovery.candidates(miniaod)
    except NoOfficialNano:
        paths = []
    covered = np.zeros(len(values), dtype=bool)
    official = []
    groups = []
    for path in sorted(set(uri(p, redirector) for p in paths)):
        nano, nano_tree = open_remote(path)
        try:
            nano_keys = keys(nano_tree)
            order = unique_order(nano_keys, path)
            rows, entries = match(values, nano_keys[order], order)
            if covered[rows].any():
                raise RuntimeError("Official Nano ambiguously matches input events")
            covered[rows] = True
            entry_order = np.argsort(entries)
            groups.append(rows[entry_order])
            entries = entries[entry_order]
            official.append(official_record(path, nano.GetUUID().AsString(), len(nano_keys), entries))
        finally:
            nano.Close()
    matched = np.concatenate(groups) if groups else np.empty(0, dtype=np.int64)
    missing = np.flatnonzero(~covered)
    return matched, missing, official


def recover_data(config, directory, wanted, *, all_missing, indexed):
    """Run the original full data configuration only for confirmed gaps."""
    nano = directory / "recovered.root"
    capture = directory / "recovered_index.root" if indexed else None
    cfg = directory / "recover_cfg.py"
    with cfg.open("w") as out:
        out.write(config.read_text() + "\n")
        print(f"process.NANOAODoutput.fileName = {'file:' + str(nano)!r}", file=out)
        if not all_missing:
            # These exact IDs already passed the original lumi mask and event cap.
            # A gap can occur after the first N input events in file order.
            ranges = directory / "events.txt"
            with ranges.open("w") as events:
                for run, lumi, event in wanted:
                    print(f"{run}:{lumi}:{event}-{run}:{lumi}:{event}", file=events)
            print("process.maxEvents.input = -1", file=out)
            print("if hasattr(process.source, 'lumisToProcess'): del process.source.lumisToProcess", file=out)
            print(f"with open({str(ranges)!r}) as events:", file=out)
            print("    process.source.eventsToProcess = cms.untracked.VEventRange(*events.read().splitlines())",
                  file=out)
        if indexed:
            print("from PhysicsTools.NanoTuples.ak15Index_cff import addAK15Index", file=out)
            print(f"addAK15Index(process, {str(capture)!r})", file=out)
    print(f"Recovering {len(wanted)} unmatched data events from MiniAOD", flush=True)
    subprocess.run(["cmsRun", str(cfg)], check=True)
    return nano, capture


def copy_recovered(path, output, wanted, branches):
    source, tree = open_nano(path)
    try:
        if (source.TestBit(ROOT.TFile.kRecovered) or not tree.GetBranch("PFMET_pt")
                or set(selected_branches(tree)) != set(branches)):
            raise RuntimeError("Incomplete recovered data Nano or inconsistent AK15 schema")
        recovered = keys(tree)
        if len(recovered) != len(wanted):
            raise RuntimeError("Wrong recovered data event count")
        # The full job may complete events in a different order.
        rows = positions(recovered, wanted)
        copy_rows(tree, output, MISSING_TREE, rows)
        return {b.GetName() for b in tree.GetListOfBranches()}
    finally:
        source.Close()


def partition(input_path: Path, output_path: Path, *, miniaod: str,
              official_datasets: list[str], redirector="root://cms-xrd-global.cern.ch/",
              scratch: Path | None = None, expected_events: int | None = None,
              ak15_index: Path | None = None, data_config: Path | None = None,
              lumi_ranges: str | None = None) -> dict:
    if input_path.resolve() == output_path.resolve():
        raise ValueError("Input and output must be different files")
    if not official_datasets:
        raise ValueError("Select an exact official Nano dataset before removing standard branches")
    source, tree = open_nano(input_path)
    try:
        branches = selected_branches(tree)
        source_dataset = official_dataset(miniaod)
        is_mc = source_dataset.endswith("/MINIAODSIM")
        tier = "/NANOAODSIM" if is_mc else "/NANOAOD"
        if not all(d.endswith(tier) for d in official_datasets):
            raise ValueError("Official dataset tier does not match the source Mini")
        full_branches = {b.GetName() for b in tree.GetListOfBranches()}
        if is_mc and data_config is not None:
            raise ValueError("Data recovery is unavailable for MC")
        if is_mc and lumi_ranges is not None:
            raise ValueError("Lumi selection is only supported for data")
        if not is_mc and data_config is None and "PFMET_pt" not in full_branches:
            raise RuntimeError("Input must be a full customized Nano with standard PFMET_pt; "
                               "an old AK15-only friend cannot recover missing branches")
        values = keys(tree)
        if is_mc:
            args = (values, miniaod, official_datasets, redirector, expected_events)
            if ak15_index:
                matched, official, extra, entries = select_mc(*args, with_entries=True)
            else:
                matched, official, extra = select_mc(*args)
            missing = np.empty(0, dtype=np.int64)
        else:
            order = unique_order(values, str(input_path))
            mismatch = expected_events is not None and len(values) != expected_events
            if mismatch and not lumi_ranges:
                raise RuntimeError("Customized Nano event count differs from the production input")
            extra = {}
            if mismatch or ak15_index:
                raw, uuid = read_file_keys(uri(miniaod, redirector), None, mini=True)
            if mismatch:
                # DBS can assign the right file total to the wrong lumisections.
                # Compare all three integer fields, independent of stream order.
                selected = selected_mini_keys(raw, lumi_ranges)
                if not np.array_equal(np.sort(selected), values[order]):
                    raise RuntimeError(
                        f"Customized Nano event IDs differ from selected MiniAOD "
                        f"(Nano {len(values)}, MiniAOD {len(selected)}, DBS {expected_events})")
                extra["lumi_count_check"] = {"dbs_events": expected_events,
                                             "selected_mini_events": len(selected), "mini_uuid": uuid}
                print(f"DBS expected {expected_events} events, verified all {len(selected)} "
                      "selected MiniAOD event IDs against customized Nano", flush=True)
            matched, missing, official = select_data(values, miniaod, official_datasets, redirector)
            if ak15_index:
                entries = positions(raw, values[np.concatenate((matched, missing))])
                extra.update(raw_mini_uuid=uuid, raw_mini_events=len(raw))
        if ak15_index:
            extra["ak15_index_version"] = INDEX_VERSION
        lumis = Counter((int(v["run"]), int(v["luminosityBlock"])) for v in values[missing])
        report = {"format": FORMAT, "miniaod": lfn(miniaod),
                  "official_datasets": sorted(set(official_datasets)), "official_files": official,
                  "source_uuid": source.GetUUID().AsString(),
                  "event_keys_sha256": hashlib.sha256(values.tobytes()).hexdigest(),
                  "events": len(values), "friend_events": len(matched), "full_events": len(missing),
                  "missing_lumis": [{"run": run, "luminosityBlock": lumi, "events": count}
                                    for (run, lumi), count in sorted(lumis.items())], **extra}
        with tempfile.TemporaryDirectory(prefix="nano_partition_", dir=output_path.parent) as directory:
            directory = Path(directory).resolve()
            recovered = missing_capture = None
            if len(missing) and data_config is not None:
                recovered, missing_capture = recover_data(
                    data_config, directory, values[missing], all_missing=not len(matched),
                    indexed=ak15_index is not None)
            produced = directory / "partition.root"
            output = ROOT.TFile.Open(str(produced), "RECREATE", "", source.GetCompressionSettings())
            if not output or output.IsZombie():
                raise RuntimeError(f"Cannot create partitioned friend: {produced}")
            try:
                copy_rows(tree, output, "Events", matched, branches)
                if recovered is not None:
                    full_branches = copy_recovered(recovered, output, values[missing], branches)
                elif len(missing):
                    copy_rows(tree, output, MISSING_TREE, missing)
                if ak15_index:
                    write_indices(ak15_index, output, values, matched, missing, entries,
                                  missing_capture=missing_capture)
                for name in ("Runs", "LuminosityBlocks"):
                    metadata = source.Get(name)
                    if metadata:
                        output.cd()
                        if metadata.CloneTree(-1, "fast").Write() <= 0:
                            raise RuntimeError(f"Cannot copy {name}")
                for name, value in (("sourceMiniAOD", miniaod), (METADATA, json.dumps(report))):
                    if output.WriteTObject(ROOT.TObjString(value), name) <= 0:
                        raise RuntimeError(f"Cannot write {name}")
                tag = source.Get("tag")
                if tag and output.WriteTObject(tag, "tag") <= 0:
                    raise RuntimeError("Cannot copy Nano tag")
            finally:
                output.Close()
            check, friend_tree = open_nano(produced)
            try:
                if ak15_index:
                    validate_indices(check, report, entries)
                if (not np.array_equal(keys(friend_tree), values[matched]) or
                        {b.GetName() for b in friend_tree.GetListOfBranches()} != set(branches)):
                    raise RuntimeError("Saved friend event IDs or branches differ from the input")
                if len(missing):
                    full_tree = check.Get(MISSING_TREE)
                    if (not full_tree or not np.array_equal(keys(full_tree), values[missing]) or
                            {b.GetName() for b in full_tree.GetListOfBranches()} != full_branches):
                        raise RuntimeError("Saved full event IDs or branches differ from the input")
            finally:
                check.Close()
            produced.replace(output_path)
        return report
    finally:
        source.Close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--miniaod", required=True)
    parser.add_argument("--official-dataset", action="append", required=True)
    parser.add_argument("--redirector", default="root://cms-xrd-global.cern.ch/")
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--ak15-index", type=Path, help="Temporary AK15 capture from cmsRun")
    parser.add_argument("--data-config", type=Path, help="Original full cmsRun config for data gaps")
    parser.add_argument("--expected-events", type=int)
    parser.add_argument("--lumi-ranges", help="Same complete-lumi selection as PoolSource.lumisToProcess")
    args = parser.parse_args()
    result = partition(args.input, args.output, miniaod=args.miniaod,
                       official_datasets=args.official_dataset, redirector=args.redirector,
                       scratch=args.scratch, expected_events=args.expected_events,
                       ak15_index=args.ak15_index, data_config=args.data_config, lumi_ranges=args.lumi_ranges)
    outcome = (f"{result['dropped_events']} dropped {result['dropped_by_reason']}"
               if "dropped_events" in result else f"{result['full_events']} full in {MISSING_TREE}")
    print(f"Checked friend: {result['events']} customized rows, {result['friend_events']} AK15-only, {outcome}", flush=True)


if __name__ == "__main__":
    main()
