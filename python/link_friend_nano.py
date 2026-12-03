#!/usr/bin/env python3
"""Validate and align AK15 friends to official NanoAOD during production."""

from __future__ import annotations

import argparse
from array import array
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

import numpy as np
import ROOT

try:
    from PhysicsTools.NanoTuples.friend_nano import COLLECTIONS, EVENT_KEYS, open_nano, selected_branches
except ImportError:
    from friend_nano import COLLECTIONS, EVENT_KEYS, open_nano, selected_branches

ROOT.PyConfig.IgnoreCommandLineOptions = True
KEY_TYPE = np.dtype([("run", "<u4"), ("luminosityBlock", "<u4"), ("event", "<u8")])
FORMAT = "NanoTuples-connected-friends-v1"


class NoOfficialNano(RuntimeError):
    """Discovery succeeded, but the requested campaign has no valid candidate."""


def lfn(path: str) -> str:
    path = urlsplit(path).path if path.startswith("root://") else path
    return "/" + path.lstrip("/")


def uri(path: str, redirector: str) -> str:
    return redirector.rstrip("/") + "/" + path if path.startswith("/store/") else path


def official_dataset(path: str) -> str:
    parts = lfn(path).strip("/").split("/")
    if len(parts) < 7 or parts[:2] not in (["store", "mc"], ["store", "data"]):
        return ""
    return f"/{parts[3]}/{parts[2]}-{parts[5]}/{parts[4]}"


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


def keys(tree) -> np.ndarray:
    columns = ROOT.RDataFrame(tree).AsNumpy(list(EVENT_KEYS))
    result = np.empty(len(columns["event"]), dtype=KEY_TYPE)
    for name in EVENT_KEYS:
        values = columns[name]
        if (values.dtype.kind not in "ui" or np.any(values < 0) or
                np.any(values > np.iinfo(KEY_TYPE.fields[name][0]).max)):
            raise RuntimeError(f"Event identifier {name} must be an unsigned-range integer")
        result[name] = values
    return result


def unique_order(values: np.ndarray, label: str) -> np.ndarray:
    order = np.argsort(values, kind="stable")
    sorted_values = values[order]
    if len(values) > 1 and np.any(sorted_values[1:] == sorted_values[:-1]):
        raise RuntimeError(f"Duplicate event identifiers in {label}")
    return order


def match(values: np.ndarray, sorted_values: np.ndarray, order: np.ndarray):
    positions = np.searchsorted(sorted_values, values)
    valid = positions < len(sorted_values)
    valid[valid] = sorted_values[positions[valid]] == values[valid]
    return np.flatnonzero(valid), order[positions[valid]]


def schema(tree):
    return {
        name: [(leaf.GetTypeName(), leaf.GetLeafCount().GetName() if leaf.GetLeafCount() else "")
               for leaf in tree.GetBranch(name).GetListOfLeaves()]
        for name in selected_branches(tree)
    }


class OfficialCache:
    def __init__(self, directory: Path):
        self.directory = directory
        self.records = {}

    def get(self, path: str):
        if path not in self.records:
            print(f"Indexing official Nano identifiers: {path}", flush=True)
            source, tree = open_nano(Path(path)) if not path.startswith("root://") else open_remote(path)
            try:
                values = keys(tree)
                order = unique_order(values, path)
                stem = hashlib.sha256(path.encode()).hexdigest()
                np.save(self.directory / (stem + "_keys.npy"), values)
                np.save(self.directory / (stem + "_sorted.npy"), values[order])
                np.save(self.directory / (stem + "_order.npy"), order)
                self.records[path] = {"stem": stem, "events": len(values), "uuid": source.GetUUID().AsString()}
            finally:
                source.Close()
        record = self.records[path]
        stem = record["stem"]
        return record, tuple(np.load(self.directory / (stem + suffix + ".npy"), mmap_mode="r")
                             for suffix in ("_keys", "_sorted", "_order"))


def open_remote(path: str):
    source = ROOT.TFile.Open(path, "READ")
    if not source or source.IsZombie():
        raise RuntimeError(f"Cannot open NanoAOD: {path}")
    tree = source.Get("Events")
    if not tree or not tree.InheritsFrom("TTree"):
        source.Close()
        raise RuntimeError(f"NanoAOD has no Events tree: {path}")
    return source, tree


def align(path: str, sources: list[dict], mappings: list[tuple], cache: OfficialCache,
          output_path: Path, allow_partial: bool) -> dict:
    record, (official_keys, _, _) = cache.get(path)
    count = record["events"]
    source_entry = np.full(count, -1, dtype=np.int64)
    chain = ROOT.TChain("Events")
    offset = 0
    for source, (raw_entries, nano_entries) in zip(sources, mappings):
        if np.any(source_entry[nano_entries] >= 0):
            raise RuntimeError(f"More than one friend matches the same event in {path}")
        source_entry[nano_entries] = offset + raw_entries
        if chain.AddFile(source["friend"], ROOT.TTree.kMaxEntries, source.get("tree", "Events")) != 1:
            raise RuntimeError(f"Cannot add friend: {source['friend']}")
        offset += source["events"]
    covered = int(np.count_nonzero(source_entry >= 0))
    if covered != count and not allow_partial:
        raise RuntimeError(f"Incomplete official Nano coverage for {path}: {covered}/{count}; "
                           "finish its MiniAOD jobs or explicitly use --allow-partial")
    chain.GetEntries()
    chain.LoadTree(0)
    chain.SetBranchStatus("*", 0)
    for name in sources[0]["schema"]:
        chain.SetBranchStatus(name, 1)
    buffers = {}
    typecodes = {"UInt_t": "I", "Int_t": "i", "ULong64_t": "Q", "Long64_t": "q"}
    counts = {"n" + collection for collection in COLLECTIONS}
    for name in set(EVENT_KEYS) | (counts & set(sources[0]["schema"])):
        leaf_type = chain.GetLeaf(name).GetTypeName()
        if leaf_type not in typecodes:
            raise RuntimeError(f"Unsupported event/count type {leaf_type} in {name}")
        buffers[name] = array(typecodes[leaf_type], [0])
        chain.SetBranchAddress(name, buffers[name])
    official, _ = open_remote(path)
    output = ROOT.TFile.Open(str(output_path), "RECREATE", "", 209)
    if not output or output.IsZombie():
        official.Close()
        raise RuntimeError(f"Cannot create aligned friend: {output_path}")
    try:
        output.cd()
        tree = chain.CloneTree(0)
        tree.SetName("Events")
        has_friend = array("b", [0])
        tree.Branch("hasAK15Friend", has_friend, "hasAK15Friend/O")
        previous_source = -1
        for entry, key in enumerate(official_keys):
            raw_entry = int(source_entry[entry])
            has_friend[0] = int(raw_entry >= 0)
            if raw_entry >= 0:
                if chain.GetEntry(raw_entry) <= 0:
                    raise RuntimeError(f"Cannot read friend entry {raw_entry}")
                current_source = chain.GetTreeNumber()
                if current_source != previous_source:
                    if chain.GetFile().GetUUID().AsString() != sources[current_source]["uuid"]:
                        raise RuntimeError("A source friend changed during connection")
                    previous_source = current_source
                if any(int(buffers[name][0]) != int(key[name]) for name in EVENT_KEYS):
                    raise RuntimeError(f"Friend changed during connection at official entry {entry}")
            else:
                for name in counts & buffers.keys():
                    buffers[name][0] = 0
                for name in EVENT_KEYS:
                    buffers[name][0] = int(key[name])
            if tree.Fill() <= 0:
                raise RuntimeError(f"Cannot write aligned entry {entry}")
        if tree.GetEntries() != count or tree.Write() <= 0:
            raise RuntimeError(f"Incomplete aligned friend for {path}")
        for name in ("Runs", "LuminosityBlocks"):
            metadata = official.Get(name)
            if metadata:
                output.cd()
                if metadata.CloneTree(-1, "fast").Write() <= 0:
                    raise RuntimeError(f"Cannot copy official {name}")
        tag = official.Get("tag")
        if tag and output.WriteTObject(tag, "tag") <= 0:
            raise RuntimeError("Cannot copy official Nano tag")
        connection = {"format": FORMAT, "nano": path, "nano_uuid": record["uuid"],
                      "events": count, "covered_events": covered,
                      "sources": [{"miniaod": source["miniaod"], "friend": source["friend"],
                                   "uuid": source["uuid"], "events": source["events"],
                                   "matched_events": len(mapping[0])}
                                  for source, mapping in zip(sources, mappings)]}
        if output.WriteTObject(ROOT.TObjString(json.dumps(connection)), "NanoTuplesConnection") <= 0:
            raise RuntimeError("Cannot write Nano/friend connection metadata")
    finally:
        output.Close()
        official.Close()
    check, checked = open_nano(output_path)
    try:
        if not np.array_equal(keys(checked), official_keys):
            raise RuntimeError(f"Aligned friend event order differs from {path}")
        if checked.GetEntries("hasAK15Friend") != covered:
            raise RuntimeError(f"Aligned friend coverage differs from {path}")
    finally:
        check.Close()
    return {"nano": path, "friend": output_path.name, "events": count,
            "covered_events": covered, "nano_uuid": record["uuid"]}


def preserve_missing(source_record: dict, rows: np.ndarray, expected_keys: np.ndarray,
                     output_path: Path) -> dict:
    """Make a local full Nano pair for events absent from the selected official Nano."""
    source, _ = open_remote(source_record["friend"])
    output = None
    try:
        if source.GetUUID().AsString() != source_record["uuid"]:
            raise RuntimeError("A source friend changed during connection")
        tree = source.Get("MissingEvents")
        if not tree:
            raise RuntimeError("Missing full event payload for unmatched rows")
        output = ROOT.TFile.Open(str(output_path), "RECREATE", "", source.GetCompressionSettings())
        output.cd()
        copied = tree.CloneTree(0)
        copied.SetName("Events")
        present = array("b", [1])
        copied.Branch("hasAK15Friend", present, "hasAK15Friend/O")
        for entry in rows:
            if tree.GetEntry(int(entry)) <= 0 or copied.Fill() <= 0:
                raise RuntimeError("Cannot preserve a full unmatched event")
        if copied.Write() <= 0:
            raise RuntimeError("Cannot write full unmatched events")
        # Source-level sums overlap the official sample; retain them as provenance.
        for name in ("Runs", "LuminosityBlocks"):
            metadata = source.Get(name)
            if metadata:
                output.cd()
                provenance = metadata.CloneTree(-1, "fast")
                provenance.SetName("Source" + name)
                if provenance.Write() <= 0:
                    raise RuntimeError(f"Cannot retain source {name}")
        # Recompute the usual event normalization for only these extra events.
        names = ["run"] + (["genWeight"] if copied.GetBranch("genWeight") else [])
        columns = ROOT.RDataFrame(copied).AsNumpy(names)
        output.cd()
        runs = ROOT.TTree("Runs", "Normalization for full unmatched events only")
        run = array("I", [0])
        runs.Branch("run", run, "run/i")
        count, sumw, sumw2 = array("q", [0]), array("d", [0]), array("d", [0])
        if "genWeight" in columns:
            runs.Branch("genEventCount", count, "genEventCount/L")
            runs.Branch("genEventSumw", sumw, "genEventSumw/D")
            runs.Branch("genEventSumw2", sumw2, "genEventSumw2/D")
        for number in np.unique(columns["run"]):
            run[0] = int(number)
            selected = columns["run"] == number
            if "genWeight" in columns:
                weights = columns["genWeight"][selected].astype(np.float64)
                count[0] = len(weights)
                sumw[0] = float(weights.sum())
                sumw2[0] = float(np.dot(weights, weights))
            runs.Fill()
        if runs.Write() <= 0:
            raise RuntimeError("Cannot write unmatched-event normalization")
        tag = source.Get("tag")
        if tag and output.WriteTObject(tag, "tag") <= 0:
            raise RuntimeError("Cannot copy unmatched Nano tag")
        pair = {"nano": output_path.name, "friend": output_path.name,
                "events": len(rows), "covered_events": len(rows),
                "nano_uuid": output.GetUUID().AsString(), "kind": "full_missing"}
        connection = {**pair, "format": FORMAT,
                      "sources": [{"miniaod": source_record["miniaod"],
                                   "friend": source_record["friend"],
                                   "uuid": source_record["uuid"], "events": len(rows)}]}
        if output.WriteTObject(ROOT.TObjString(json.dumps(connection)), "NanoTuplesConnection") <= 0:
            raise RuntimeError("Cannot write unmatched-event connection metadata")
    finally:
        if output:
            output.Close()
        source.Close()
    check, checked = open_nano(output_path)
    try:
        if not np.array_equal(keys(checked), expected_keys):
            raise RuntimeError("Full unmatched event payload changed during connection")
    finally:
        check.Close()
    return pair


def connect(plan_path: Path, output_directory: Path, *, redirector="root://cms-xrd-global.cern.ch/",
            scratch: Path | None = None, allow_partial=False) -> dict:
    plan = json.loads(plan_path.read_text())
    inputs = plan.get("inputs", [])
    if not inputs:
        raise ValueError("The friend production plan contains no inputs")
    if output_directory.exists():
        raise FileExistsError(f"Connection output already exists: {output_directory}")
    output_directory.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix="nano_connections_", dir=output_directory.parent))
    workspace = None
    try:
        workspace = Path(tempfile.mkdtemp(prefix="nano_keys_", dir=scratch))
        cache = OfficialCache(workspace)
        discovery = Discovery(plan.get("official_datasets", []))
        groups = {}
        seen_sources = set()
        seen_friends = set()
        reference_schema = None
        checked_events = 0
        fallbacks = []
        fallback_keys = []
        official_matched_events = 0
        full_missing_events = 0
        for index, item in enumerate(inputs):
            miniaod = item["miniaod"]
            if lfn(miniaod) in seen_sources:
                raise RuntimeError(f"Repeated MiniAOD in the production plan: {miniaod}")
            seen_sources.add(lfn(miniaod))
            if lfn(item["friend"]) in seen_friends:
                raise RuntimeError(f"Repeated friend file in the production plan: {item['friend']}")
            seen_friends.add(lfn(item["friend"]))
            print(f"Checking input {index + 1}/{len(inputs)}: {miniaod}", flush=True)
            source, tree = open_remote(item["friend"])
            try:
                actual_source = source.Get("sourceMiniAOD")
                if actual_source and lfn(str(actual_source.GetString())) != lfn(miniaod):
                    raise RuntimeError(f"Friend MiniAOD provenance differs from its production plan: {item['friend']}")
                if tree.GetBranch("hasAK15Friend"):
                    raise RuntimeError("Connection inputs must be raw friends, not already aligned files")
                source_uuid = source.GetUUID().AsString()
                metadata = source.Get("NanoTuplesFriendCheck")
                partition = json.loads(str(metadata.GetString())) if metadata else None
                full_tree = source.Get("MissingEvents")
                if full_tree and not partition:
                    raise RuntimeError("Full missing-event payload has no production check metadata")
                if partition and (partition.get("format") not in ("NanoTuples-partitioned-friend-v1", "NanoTuples-mapped-friend-v2") or
                                  partition.get("miniaod") != lfn(miniaod) or
                                  set(partition.get("official_datasets", [])) != set(discovery.datasets)):
                    raise RuntimeError("Friend check metadata differs from the production plan")
                streams = []
                for tree_name, stream in (("Events", tree), ("MissingEvents", full_tree)):
                    if not stream:
                        continue
                    signature = schema(stream)
                    if reference_schema is not None and signature != reference_schema:
                        raise RuntimeError("Friend branch schemas differ within one sample")
                    reference_schema = signature
                    source_keys = keys(stream)
                    unique_order(source_keys, item["friend"] + ":" + tree_name)
                    record = {"miniaod": miniaod, "friend": item["friend"], "tree": tree_name,
                              "events": len(source_keys), "schema": signature, "uuid": source_uuid}
                    streams.append((record, source_keys))
                all_keys = np.concatenate([values for _, values in streams])
                unique_order(all_keys, item["friend"])
                if len(all_keys) != item["expected_events"]:
                    raise RuntimeError(f"Friend event count differs from its production plan: {item['friend']}")
                if partition and (partition.get("events") != len(all_keys) or
                                  partition.get("friend_events") != len(streams[0][1]) or
                                  partition.get("full_events") != (len(streams[1][1]) if len(streams) > 1 else 0)):
                    raise RuntimeError("Partition event counts differ from their metadata")
            finally:
                source.Close()
            try:
                paths = discovery.candidates(miniaod)
            except NoOfficialNano:
                if not partition:
                    raise
                paths = []
            paths = sorted(set(uri(path, redirector) for path in paths))
            for stream_index, (source_record, source_keys) in enumerate(streams):
                counts = np.zeros(len(source_keys), dtype=np.uint32)
                for path in paths:
                    _, (_, sorted_keys, order) = cache.get(path)
                    raw_entries, nano_entries = match(source_keys, sorted_keys, order)
                    counts[raw_entries] += 1
                    if len(raw_entries):
                        filename = workspace / f"match_{index}_{stream_index}_{hashlib.sha256(path.encode()).hexdigest()}.npz"
                        np.savez(filename, raw=raw_entries, nano=nano_entries)
                        groups.setdefault(path, []).append((source_record, filename))
                missing = np.flatnonzero(counts == 0)
                ambiguous = int(np.count_nonzero(counts > 1))
                if ambiguous or (len(missing) and source_record["tree"] != "MissingEvents"):
                    raise RuntimeError(f"Official Nano matching failed for {miniaod}: "
                                       f"{len(missing)} missing, {ambiguous} multiply matched events")
                if len(missing):
                    fallback_keys.append(source_keys[missing])
                    name = f"missing_{index}_{stream_index}.root"
                    pair = preserve_missing(source_record, missing, source_keys[missing], temporary / name)
                    fallbacks.append(pair)
                    full_missing_events += len(missing)
                official_matched_events += int(np.count_nonzero(counts == 1))
            checked_events += len(all_keys)
            print(f"Checked {len(all_keys)} events: {miniaod}", flush=True)
        if fallback_keys:
            unique_order(np.concatenate(fallback_keys), "full missing-event production")
        pairs = []
        for path, members in sorted(groups.items()):
            sources = [source for source, _ in members]
            mappings = []
            for _, filename in members:
                with np.load(filename) as mapping:
                    mappings.append((mapping["raw"], mapping["nano"]))
            basename = Path(urlsplit(path).path).stem
            name = basename + "_" + hashlib.sha256(path.encode()).hexdigest()[:12] + "_friend.root"
            pair = align(path, sources, mappings, cache, temporary / name, allow_partial)
            pairs.append(pair)
            print(f"Connected {pair['covered_events']}/{pair['events']} events: {path}", flush=True)
        pairs.extend(fallbacks)
        if sum(pair["covered_events"] for pair in pairs) != checked_events:
            raise RuntimeError("Connected event total differs from the production inputs")
        result = {"format": FORMAT, "sample": plan.get("sample"), "production": plan.get("production"),
                  "official_datasets": plan.get("official_datasets", []), "checked_events": checked_events,
                  "partial": any(pair["covered_events"] != pair["events"] for pair in pairs),
                  "official_matched_events": official_matched_events,
                  "full_missing_events": full_missing_events, "pairs": pairs}
        (temporary / "connections.json").write_text(json.dumps(result, indent=2) + "\n")
        temporary.replace(output_directory)
        return result
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
        if workspace is not None:
            shutil.rmtree(workspace)


class ConnectedNano:
    """Own paired ROOT chains; expose a dataframe over validated covered events."""

    def __init__(self, path: Path):
        path = Path(path)
        self.catalog = json.loads(path.read_text())
        if self.catalog.get("format") != FORMAT or not self.catalog.get("pairs"):
            raise ValueError("Not a nonempty NanoTuples connection catalog")
        self.nano = ROOT.TChain("Events")
        self.friend = ROOT.TChain("Events")
        for pair in self.catalog["pairs"]:
            friend_path = pair["friend"]
            if not friend_path.startswith(("/", "root://")):
                friend_path = str(path.parent / friend_path)
            nano_path = pair["nano"]
            if not nano_path.startswith(("/", "root://")):
                nano_path = str(path.parent / nano_path)
            nano_file, nano_tree = open_remote(nano_path)
            friend_file = None
            try:
                friend_file, friend_tree = open_remote(friend_path)
                metadata = friend_file.Get("NanoTuplesConnection")
                connection = json.loads(str(metadata.GetString())) if metadata else {}
                if (nano_tree.GetEntries() != pair["events"] or
                        friend_tree.GetEntries() != pair["events"] or
                        nano_file.GetUUID().AsString() != pair["nano_uuid"] or
                        connection.get("format") != FORMAT or
                        connection.get("nano") != pair["nano"] or
                        connection.get("nano_uuid") != pair["nano_uuid"] or
                        connection.get("events") != pair["events"] or
                        connection.get("covered_events") != pair["covered_events"]):
                    raise RuntimeError("Connected Nano/friend metadata differs from the production catalog")
            finally:
                if friend_file:
                    friend_file.Close()
                nano_file.Close()
            if self.nano.Add(nano_path) != 1 or self.friend.Add(friend_path) != 1:
                raise RuntimeError("Cannot open a connected Nano/friend pair")
        if self.nano.GetEntries() != self.friend.GetEntries():
            raise RuntimeError("Connected Nano/friend entry counts differ")
        self.nano.AddFriend(self.friend, "ak15")

    def dataframe(self):
        return ROOT.RDataFrame(self.nano).Filter("ak15.hasAK15Friend", "validated friend coverage")


def load_connected(path: str | Path):
    path = Path(path)
    plan = json.loads(path.read_text())
    if plan.get("friend_format") == "NanoTuples-mapped-friend-v2":
        try:
            from .mapped_nano import MappedNano
        except ImportError:
            from mapped_nano import MappedNano
        return MappedNano(plan)
    if "inputs" in plan:
        raise ValueError("Legacy plan has no worker entry maps. Use link_friend_nano.py on its outputs first.")
    return ConnectedNano(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="friend JSON production plan generated with the JDL")
    parser.add_argument("--output-dir", type=Path, required=True, help="new directory for connected friends and catalog")
    parser.add_argument("--proxy", type=Path, help="existing CMS proxy for DAS and XRootD")
    parser.add_argument("--redirector", default="root://cms-xrd-global.cern.ch/")
    parser.add_argument("--scratch", type=Path, help="local scratch for temporary event indexes")
    parser.add_argument("--allow-partial", action="store_true", help="explicitly allow a partial test production; uncovered rows are masked")
    args = parser.parse_args()
    if args.proxy:
        os.environ["X509_USER_PROXY"] = str(args.proxy.resolve())
    result = connect(args.plan, args.output_dir, redirector=args.redirector,
                     scratch=args.scratch, allow_partial=args.allow_partial)
    print(f"Connected {result['checked_events']} events in {args.output_dir / 'connections.json'}", flush=True)


if __name__ == "__main__":
    main()
