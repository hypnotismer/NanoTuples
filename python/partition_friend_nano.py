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

FORMAT = "NanoTuples-partitioned-friend-v1"
MISSING_TREE = "MissingEvents"
METADATA = "NanoTuplesFriendCheck"


def copy_rows(tree, output, name, entries, branches=None):
    """Copy exact entry numbers, preserving integer IDs and selected payload."""
    tree.SetBranchStatus("*", int(branches is None))
    for branch in branches or []:
        tree.SetBranchStatus(branch, 1)
    output.cd()
    if len(entries) == tree.GetEntries():
        copied = tree.CloneTree(-1, "fast")
    else:
        copied = tree.CloneTree(0)
        for entry in entries:
            if tree.GetEntry(int(entry)) <= 0 or copied.Fill() <= 0:
                raise RuntimeError(f"Cannot copy entry {entry} into {name}")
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
        with tempfile.TemporaryDirectory(prefix="nano_partition_keys_", dir=scratch) as directory:
            cache = link.OfficialCache(Path(directory))
            discovery = link.Discovery(official_datasets)
            try:
                paths = discovery.candidates(miniaod)
            except link.NoOfficialNano:
                paths = []
            counts = np.zeros(len(values), dtype=np.uint32)
            official = []
            for path in sorted(set(link.uri(p, redirector) for p in paths)):
                record, (_, sorted_keys, order) = cache.get(path)
                rows, _ = link.match(values, sorted_keys, order)
                counts[rows] += 1
                official.append({"uri": path, "uuid": record["uuid"],
                                 "events": record["events"], "matched_events": len(rows)})
            if np.any(counts > 1):
                raise RuntimeError("Official Nano ambiguously matches "
                                   f"{np.count_nonzero(counts > 1)} input events")
        matched = np.flatnonzero(counts == 1)
        missing = np.flatnonzero(counts == 0)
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
