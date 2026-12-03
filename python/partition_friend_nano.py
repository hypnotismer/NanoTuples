#!/usr/bin/env python3
"""Keep AK15-only rows covered by official Nano and full rows for missing events."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import tempfile

import numpy as np
import ROOT

try:
    from . import link_friend_nano as link
except ImportError:
    import link_friend_nano as link

FORMAT = "NanoTuples-mapped-friend-v2"
MISSING_TREE = "MissingEvents"
METADATA = "NanoTuplesFriendCheck"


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


def partition(input_path: Path, output_path: Path, *, miniaod: str,
              official_datasets: list[str], redirector="root://cms-xrd-global.cern.ch/",
              scratch: Path | None = None, expected_events: int | None = None) -> dict:
    if input_path.resolve() == output_path.resolve():
        raise ValueError("Input and output must be different files")
    if not official_datasets:
        raise ValueError("Select an exact official Nano dataset before removing standard branches")
    source, tree = link.open_nano(input_path)
    try:
        branches = link.selected_branches(tree)
        full_branches = {b.GetName() for b in tree.GetListOfBranches()}
        if "PFMET_pt" not in full_branches:
            raise RuntimeError("Input must be a full customized Nano with standard PFMET_pt; "
                               "an old AK15-only friend cannot recover missing branches")
        values = link.keys(tree)
        link.unique_order(values, str(input_path))
        if expected_events is not None and len(values) != expected_events:
            raise RuntimeError("Customized Nano event count differs from the production input")
        discovery = link.Discovery(official_datasets)
        try:
            paths = discovery.candidates(miniaod)
        except link.NoOfficialNano:
            paths = []
        covered = np.zeros(len(values), dtype=bool)
        official = []
        groups = []
        for path in sorted(set(link.uri(p, redirector) for p in paths)):
            nano, nano_tree = link.open_remote(path)
            try:
                nano_keys = link.keys(nano_tree)
                order = link.unique_order(nano_keys, path)
                rows, entries = link.match(values, nano_keys[order], order)
                if covered[rows].any():
                    raise RuntimeError("Official Nano ambiguously matches input events")
                covered[rows] = True
                entry_order = np.argsort(entries)
                groups.append(rows[entry_order])
                entries = entries[entry_order]
                # Half-open intervals describe the exact official rows, including gaps.
                starts = np.r_[0, 1 + np.flatnonzero(np.diff(entries) != 1)] if len(entries) else []
                stops = np.r_[starts[1:], len(entries)] if len(entries) else []
                ranges = [[int(entries[a]), int(entries[b - 1]) + 1] for a, b in zip(starts, stops)]
                official.append({"uri": path, "uuid": nano.GetUUID().AsString(),
                                 "events": len(nano_keys), "matched_events": len(rows), "ranges": ranges})
            finally:
                nano.Close()
        matched = np.concatenate(groups) if groups else np.empty(0, dtype=np.int64)
        missing = np.flatnonzero(~covered)
        lumis = Counter((int(v["run"]), int(v["luminosityBlock"])) for v in values[missing])
        report = {"format": FORMAT, "miniaod": link.lfn(miniaod),
                  "official_datasets": sorted(set(official_datasets)), "official_files": official,
                  "source_uuid": source.GetUUID().AsString(),
                  "event_keys_sha256": hashlib.sha256(values.tobytes()).hexdigest(),
                  "events": len(values), "friend_events": len(matched), "full_events": len(missing),
                  "missing_lumis": [{"run": run, "luminosityBlock": lumi, "events": count}
                                    for (run, lumi), count in sorted(lumis.items())]}
        with tempfile.TemporaryDirectory(prefix="nano_partition_", dir=output_path.parent) as directory:
            produced = Path(directory) / output_path.name
            output = ROOT.TFile.Open(str(produced), "RECREATE", "", source.GetCompressionSettings())
            if not output or output.IsZombie():
                raise RuntimeError(f"Cannot create partitioned friend: {produced}")
            try:
                copy_rows(tree, output, "Events", matched, branches)
                if len(missing):
                    copy_rows(tree, output, MISSING_TREE, missing)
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
            check, friend_tree = link.open_nano(produced)
            try:
                if (not np.array_equal(link.keys(friend_tree), values[matched]) or
                        {b.GetName() for b in friend_tree.GetListOfBranches()} != set(branches)):
                    raise RuntimeError("Saved friend event IDs or branches differ from the input")
                if len(missing):
                    full_tree = check.Get(MISSING_TREE)
                    if (not full_tree or not np.array_equal(link.keys(full_tree), values[missing]) or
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
    parser.add_argument("--expected-events", type=int)
    args = parser.parse_args()
    result = partition(args.input, args.output, miniaod=args.miniaod,
                       official_datasets=args.official_dataset, redirector=args.redirector,
                       scratch=args.scratch, expected_events=args.expected_events)
    print(f"Checked friend: {result['events']} total Events; "
          f"{result['friend_events']} AK15-only, {result['full_events']} full in {MISSING_TREE}", flush=True)


if __name__ == "__main__":
    main()
