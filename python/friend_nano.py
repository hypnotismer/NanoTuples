#!/usr/bin/env python3
"""Extract an all-event AK15 friend tree from a customized NanoAOD."""

from __future__ import annotations

import argparse
import shutil
import tempfile
from pathlib import Path

import numpy as np
import ROOT

ROOT.PyConfig.IgnoreCommandLineOptions = True

EVENT_KEYS = ("run", "luminosityBlock", "event")
COLLECTIONS = ("AK15Puppi", "AK15PuppiSubJet", "GenJetAK15", "GenSubJetAK15")
KEY_TYPE = np.dtype([("run", "<u4"), ("luminosityBlock", "<u4"), ("event", "<u8")])


def keys(tree) -> np.ndarray:
    names = list(EVENT_KEYS)
    if ROOT.IsImplicitMTEnabled():
        names.append("rdfentry_")
    columns = ROOT.RDataFrame(tree).AsNumpy(names)
    if len(columns["event"]) != tree.GetEntries():
        raise RuntimeError("Incomplete Events identifier read")
    order = np.argsort(columns["rdfentry_"]) if "rdfentry_" in columns else slice(None)
    result = np.empty(len(columns["event"]), dtype=KEY_TYPE)
    for name in EVENT_KEYS:
        values = columns[name]
        if (values.dtype.kind not in "ui" or np.any(values < 0) or
                np.any(values > np.iinfo(KEY_TYPE.fields[name][0]).max)):
            raise RuntimeError(f"Event identifier {name} must be an unsigned-range integer")
        result[name] = values[order]
    return result


def official_record(path, uuid, events, entries):
    """Half-open ranges in one official file, in friend row order."""
    ranges = []
    if len(entries):
        starts = np.r_[0, 1 + np.flatnonzero(np.diff(entries) != 1)]
        stops = np.r_[starts[1:], len(entries)]
        ranges = [[int(entries[a]), int(entries[b - 1]) + 1] for a, b in zip(starts, stops)]
    return {"uri": path, "uuid": uuid, "events": events,
            "matched_events": len(entries), "ranges": ranges}


def selected_branches(events) -> list[str]:
    available = {branch.GetName() for branch in events.GetListOfBranches()}
    required = set(EVENT_KEYS)
    for collection in COLLECTIONS:
        # Reco collections are mandatory; gen collections are copied when present.
        if collection.startswith("Gen") and not any(
            name == "n" + collection or name.startswith(collection + "_")
            for name in available
        ):
            continue
        required.add("n" + collection)
        required.update(collection + "_" + field for field in ("pt", "eta", "phi", "mass"))
    if "AK15Puppi_genJetAK15Idx" in available:
        required.add("nGenJetAK15")
    missing = required - available
    if missing:
        raise RuntimeError("Missing AK15 friend input branches: " + ", ".join(sorted(missing)))
    prefixes = tuple(collection + "_" for collection in COLLECTIONS)
    counters = {"n" + collection for collection in COLLECTIONS}
    return [
        branch.GetName() for branch in events.GetListOfBranches()
        if branch.GetName() in EVENT_KEYS or branch.GetName() in counters
        or branch.GetName().startswith(prefixes)
    ]


def open_nano(path: Path | str):
    root_file = ROOT.TFile.Open(str(path), "READ")
    if not root_file or root_file.IsZombie():
        raise RuntimeError(f"Cannot open NanoAOD: {path}")
    events = root_file.Get("Events")
    if not events or not events.InheritsFrom("TTree"):
        root_file.Close()
        raise RuntimeError(f"NanoAOD has no Events tree: {path}")
    return root_file, events


def friend(input_path: Path, output_path: Path, miniaod: str | None = None) -> tuple[int, int]:
    if input_path.resolve() == output_path.resolve():
        raise ValueError("Input and output must be different files")
    source, events = open_nano(input_path)
    temporary = None
    try:
        branches = selected_branches(events)
        total = events.GetEntries()
        temporary = Path(tempfile.mkdtemp(prefix="nano_friend_", dir=output_path.parent))
        produced = temporary / output_path.name
        output = ROOT.TFile.Open(str(produced), "RECREATE", "", source.GetCompressionSettings())
        if not output or output.IsZombie():
            raise RuntimeError(f"Cannot create AK15 friend: {produced}")
        try:
            events.SetBranchStatus("*", 0)
            for name in branches:
                events.SetBranchStatus(name, 1)
            output.cd()
            copied = events.CloneTree(-1, "fast")
            if not copied or copied.GetEntries() != total or copied.Write() <= 0:
                raise RuntimeError("Failed to copy every event into the AK15 friend")
            # Preserve normalization and lumi information, but omit the large
            # MetaData/ParameterSets provenance trees.
            for name in ("Runs", "LuminosityBlocks"):
                tree = source.Get(name)
                if tree:
                    if not tree.InheritsFrom("TTree"):
                        raise RuntimeError(f"NanoAOD {name} is not a TTree")
                    output.cd()
                    if tree.CloneTree(-1, "fast").Write() <= 0:
                        raise RuntimeError(f"Failed to copy NanoAOD {name}")
            if miniaod:
                if output.WriteTObject(ROOT.TObjString(miniaod), "sourceMiniAOD") <= 0:
                    raise RuntimeError("Failed to record source MiniAOD")
            tag = source.Get("tag")
            if tag and output.WriteTObject(tag, "tag") <= 0:
                raise RuntimeError("Failed to copy NanoAOD tag")
        finally:
            output.Close()
        check_file, check_events = open_nano(produced)
        try:
            if check_events.GetEntries() != total:
                raise RuntimeError("AK15 friend event count differs from the input")
            if {b.GetName() for b in check_events.GetListOfBranches()} != set(branches):
                raise RuntimeError("AK15 friend branch selection differs from the input")
        finally:
            check_file.Close()
        produced.replace(output_path)
        return total, len(branches)
    finally:
        source.Close()
        if temporary is not None:
            shutil.rmtree(temporary)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="full customized NanoAOD ROOT file")
    parser.add_argument("output", type=Path, help="all-event AK15 friend ROOT file")
    parser.add_argument("--miniaod", help="source MiniAOD LFN/URI for production association")
    args = parser.parse_args()
    total, branches = friend(args.input, args.output, args.miniaod)
    print(f"AK15 friend: kept all {total} Events and {branches} branches in {args.output}", flush=True)


if __name__ == "__main__":
    main()
