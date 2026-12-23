"""Attach AK15 inputs to the final friend order, including unmatched data."""

from array import array
import json

import numpy as np
import ROOT

if __package__:
    from .friend_nano import keys
else:
    from friend_nano import keys

INDEX_VERSION = 1
FULL_METADATA = "NanoTuplesAK15Index"
INDEX_TREES = (("Events", "AK15Index"), ("MissingEvents", "AK15MissingIndex"))


def positions(source, wanted):
    """Return physical entries. Duplicates outside the retained set are allowed."""
    order = np.argsort(source)
    ordered = source[order]
    starts = ordered.searchsorted(wanted)
    if np.any(ordered.searchsorted(wanted, side="right") - starts != 1):
        raise RuntimeError("Missing or ambiguous event in AK15 index or source MiniAOD")
    return order[starts]


def write_indices(path, output, values, matched, missing, entries, *, missing_capture=None):
    if len(matched) + len(missing) != len(entries) or len(np.unique(entries)) != len(entries):
        raise RuntimeError("Invalid MiniAOD entry mapping")
    _write_index(path, output, "AK15Index", values, values[matched], entries[:len(matched)])
    if len(missing):
        # A second cmsRun has its own jet ordering and capture, both for the gap only.
        expected = values if missing_capture is None else values[missing]
        _write_index(missing_capture or path, output, "AK15MissingIndex",
                     expected, values[missing], entries[len(matched):])


def _write_index(path, output, name, expected, wanted, entries):
    with ROOT.TFile.Open(str(path), "READ") as capture:
        tree = capture.Get("ak15Index/AK15Index")
        if capture.TestBit(ROOT.TFile.kRecovered) or not tree or tree.GetEntries() != len(expected):
            raise RuntimeError("Incomplete AK15 capture")
        # TFileService and NanoAODOutputModule can see streams in different orders.
        captured = keys(tree)
        if not np.array_equal(np.sort(captured), np.sort(expected)):
            raise RuntimeError("AK15 capture and customized Nano event keys differ")
        rows = positions(captured, wanted)
        output.cd()
        index = tree.CloneTree(0)
        index.SetName(name)
        entry = array("q", [0])
        index.Branch("miniEntry", entry, "miniEntry/L")
        for branch in index.GetListOfBranches():
            branch.SetCompressionSettings(output.GetCompressionSettings())
        for row, physical in zip(rows, entries):
            entry[0] = int(physical)
            if tree.GetEntry(int(row)) <= 0 or index.Fill() < 0:
                raise RuntimeError("Cannot copy AK15 input row")
        if index.Write() <= 0:
            raise RuntimeError(f"Cannot write {name}")


def validate_indices(root, report, entries=None):
    """Check both mappings while the output is still local and unpublished."""
    if report.get("ak15_index_version") != INDEX_VERSION or not report.get("raw_mini_uuid"):
        raise RuntimeError("Expected a friend made with --save-ak15-index")
    offset = 0
    lumis = set()
    for (name, index_name), size in zip(INDEX_TREES, (report["friend_events"], report["full_events"])):
        data, index = root.Get(name), root.Get(index_name)
        if name == "MissingEvents" and not size and not data and not index:
            continue
        if not data or not index or data.GetEntries() != size or index.GetEntries() != size:
            raise RuntimeError(f"Missing or incomplete {index_name} or {name}")
        for suffix in ("nConstituents", "constituentIdx", "rawPx", "rawPy", "rawPz", "rawE"):
            branch = index.GetBranch("AK15Puppi_" + suffix)
            if not branch or branch.GetEntries() != size:
                raise RuntimeError(f"Incomplete {index_name} column {suffix}")
        identifiers = keys(data)
        if not np.array_equal(identifiers, keys(index)):
            raise RuntimeError(f"{index_name} and {name} are not aligned")
        if entries is None:
            lumis.update(zip(identifiers["run"].tolist(), identifiers["luminosityBlock"].tolist()))
        if size:
            counts = ROOT.RDataFrame(data).AsNumpy(["nAK15Puppi"])["nAK15Puppi"]
            df = ROOT.RDataFrame(index).Define("nIndexedJets", "AK15Puppi_nConstituents.size()")
            df = df.Define("validIndex", """
                AK15Puppi_rawPx.size() == nIndexedJets && AK15Puppi_rawPy.size() == nIndexedJets &&
                AK15Puppi_rawPz.size() == nIndexedJets && AK15Puppi_rawE.size() == nIndexedJets &&
                std::accumulate(AK15Puppi_nConstituents.begin(), AK15Puppi_nConstituents.end(), 0ULL)
                    == AK15Puppi_constituentIdx.size()
            """)
            columns = df.AsNumpy(["miniEntry", "nIndexedJets", "validIndex"])
            if not columns["validIndex"].all() or not np.array_equal(columns["nIndexedJets"], counts):
                raise RuntimeError(f"Wrong jet counts in {index_name}")
            if entries is not None and not np.array_equal(columns["miniEntry"], entries[offset:offset + size]):
                raise RuntimeError(f"Wrong MiniAOD entries in {index_name}")
        offset += size
    return sorted(lumis)


def inspect_friend(path):
    root = ROOT.TFile.Open(path, "READ")
    try:
        metadata = root.Get("NanoTuplesFriendCheck") or root.Get(FULL_METADATA)
        if root.IsZombie() or root.TestBit(ROOT.TFile.kRecovered) or not metadata:
            raise RuntimeError("Cannot open indexed Nano metadata")
        report = json.loads(str(metadata.GetString()))
        report["retag_lumis"] = validate_indices(root, report)
        report["friend_uuid"] = root.GetUUID().AsString()
        return report
    finally:
        root.Close()


if __name__ == "__main__":
    import sys
    print(json.dumps(inspect_friend(sys.argv[1])))
