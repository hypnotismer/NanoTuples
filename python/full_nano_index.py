"""Append an AK15 index to a worker's local full Nano before publication."""

import argparse
import json
from pathlib import Path

import numpy as np
import ROOT

if __package__:
    from .friend_index import FULL_METADATA, INDEX_VERSION, positions, validate_indices, write_indices
    from .friend_nano import keys
    from .mc_friend import read_file_keys
else:
    from friend_index import FULL_METADATA, INDEX_VERSION, positions, validate_indices, write_indices
    from friend_nano import keys
    from mc_friend import read_file_keys

ROOT.PyConfig.IgnoreCommandLineOptions = True


def attach(path, capture, miniaod, mode, expected_events=-1, local_mini=None):
    """Keep Events and all other Nano products intact, without an official Nano."""
    raw, uuid = read_file_keys(local_mini or miniaod, None, mini=True)
    expected = len(raw) if expected_events < 0 else min(expected_events, len(raw))
    if not Path(path).is_file():
        raise FileNotFoundError(path)
    with ROOT.TFile.Open(str(path), "UPDATE") as output:
        tree = output.Get("Events")
        if (output.TestBit(ROOT.TFile.kRecovered) or not tree or tree.GetEntries() != expected
                or output.Get("AK15Index") or output.Get("NanoTuplesFriendCheck")):
            raise RuntimeError("Expected an unindexed full Nano with the requested event count")
        values = keys(tree)
        entries = positions(raw, values)
        write_indices(capture, output, values, np.arange(expected),
                      np.empty(0, dtype=np.int64), entries)
        # The retag reader routes the first count to Events, the second to MissingEvents.
        report = dict(ak15_index_version=INDEX_VERSION, miniaod=miniaod, mode=mode,
                      raw_mini_uuid=uuid, raw_mini_events=len(raw),
                      friend_events=expected, full_events=0)
        if output.WriteTObject(ROOT.TObjString(json.dumps(report)), FULL_METADATA) <= 0:
            raise RuntimeError("Cannot write full Nano AK15 index metadata")
    with ROOT.TFile.Open(str(path), "READ") as check:
        if check.TestBit(ROOT.TFile.kRecovered) or not check.Get(FULL_METADATA):
            raise RuntimeError("Cannot reopen full Nano AK15 index")
        validate_indices(check, report, entries)
    print(f"Verified AK15 index for {expected} full Nano events", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("capture", type=Path)
    parser.add_argument("miniaod")
    parser.add_argument("mode", choices=["data", "mc"])
    parser.add_argument("expected_events", type=int)
    parser.add_argument("--local-mini")
    attach(**vars(parser.parse_args()))
