"""Open completed worker outputs from their original submission plan."""

import json
from pathlib import Path

import ROOT


def column_types(tree, names=None):
    frame = ROOT.RDataFrame(tree)
    if names is None:
        names = [b.GetName() for b in tree.GetListOfBranches()]
    return {n: str(frame.GetColumnType(n)) for n in names}


class MappedNano:
    def __init__(self, plan):
        try:
            from . import link_friend_nano as link
        except ImportError:
            import link_friend_nano as link

        header = Path(__file__).resolve().with_name("MappedNano.hxx")
        if not ROOT.gInterpreter.Declare(f'#include "{header}"'):
            raise RuntimeError("Cannot load the NanoTuples mapped ROOT reader")
        main = ROOT.std.vector("NanoTuples::InputTree")()
        friends = ROOT.std.vector("NanoTuples::InputTree")()
        ranges = ROOT.std.vector("NanoTuples::Range")()
        main_offsets = {}
        claimed = {}
        main_size = friend_size = total = 0
        seen = set()
        missing_sources = {}
        friend_types = None
        fallback_types = None
        official_example = None

        for item in plan["inputs"]:
            mini, path = link.lfn(item["miniaod"]), item["friend"]
            if mini in seen:
                raise ValueError(f"Repeated MiniAOD in plan: {mini}")
            seen.add(mini)
            file, tree = link.open_remote(path)
            try:
                metadata = file.Get("NanoTuplesFriendCheck")
                data = json.loads(str(metadata.GetString())) if metadata else {}
                if (data.get("format") != plan["friend_format"] or data.get("miniaod") != mini or
                        sorted(plan["official_datasets"]) != data.get("official_datasets") or
                        tree.GetEntries() != data.get("friend_events") or
                        data.get("events") != item["expected_events"] or
                        data["friend_events"] + data["full_events"] != data["events"]):
                    raise RuntimeError(f"Worker output does not match submission plan: {path}")
                uuid = file.GetUUID().AsString()
                names = [b.GetName() for b in tree.GetListOfBranches()]
                if friend_types is None:
                    friend_types = column_types(tree, names)
                elif set(names) != friend_types.keys():
                    raise RuntimeError(f"Different AK15 schemas in {path}")
                if data["friend_events"]:
                    friends.push_back(ROOT.NanoTuples.InputTree(path, "Events", uuid, data["friend_events"]))
                used = 0
                for f in data["official_files"]:
                    if not f["matched_events"]:
                        continue
                    uri, fid, size = f["uri"], f["uuid"], f["events"]
                    if fid not in main_offsets:
                        main_offsets[fid] = (main_size, size)
                        main.push_back(ROOT.NanoTuples.InputTree(uri, "Events", fid, size))
                        main_size += size
                        official_example = uri
                    offset, original_size = main_offsets[fid]
                    if size != original_size:
                        raise RuntimeError(f"Inconsistent official file size: {uri}")
                    count = 0
                    for start, stop in f["ranges"]:
                        if not 0 <= start < stop <= size:
                            raise ValueError(f"Invalid official entry range in {path}")
                        claimed.setdefault(fid, []).append((start, stop))
                        length = stop - start
                        total += length
                        ranges.push_back(ROOT.NanoTuples.Range(total, offset + start, friend_size + used))
                        used += length
                        count += length
                    if count != f["matched_events"]:
                        raise ValueError(f"Invalid mapped event count in {path}")
                if used != data["friend_events"]:
                    raise ValueError(f"Incomplete worker entry map in {path}")
                friend_size += used
                missing = data["full_events"]
                if missing:
                    tree = file.Get("MissingEvents")
                    if not tree or tree.GetEntries() != missing:
                        raise RuntimeError(f"Incomplete full event payload: {path}")
                    if fallback_types is None:
                        fallback_types = column_types(tree)
                    for lumi in data["missing_lumis"]:
                        key = lumi["run"], lumi["luminosityBlock"]
                        missing_sources.setdefault(key, []).append(path)
                    full = ROOT.NanoTuples.InputTree(path, "MissingEvents", uuid, missing)
                    main.push_back(full)
                    friends.push_back(full)
                    total += missing
                    ranges.push_back(ROOT.NanoTuples.Range(total, main_size, friend_size))
                    main_size += missing
                    friend_size += missing
            finally:
                file.Close()

        # One official entry may be claimed only once. For fallback-only rows
        # the analogous collision is possible only for jobs sharing a run/lumi.
        shared = {k for k, paths in missing_sources.items() if len(paths) > 1}
        if shared:
            seen_missing = set()
            for path in sorted({p for k in shared for p in missing_sources[k]}):
                file, _ = link.open_remote(path)
                try:
                    for row in link.keys(file.Get("MissingEvents")):
                        lumi = int(row["run"]), int(row["luminosityBlock"])
                        if lumi in shared:
                            key = (*lumi, int(row["event"]))
                            if key in seen_missing:
                                raise ValueError(f"Repeated full fallback event {key}")
                            seen_missing.add(key)
                finally:
                    file.Close()

        for fid, intervals in claimed.items():
            intervals.sort()
            if any(a[1] > b[0] for a, b in zip(intervals, intervals[1:])):
                raise ValueError(f"Workers claim overlapping entries in official file {fid}")
        if official_example:
            file, tree = link.open_remote(official_example)
            try:
                types = column_types(tree)
            finally:
                file.Close()
        elif fallback_types:
            types = fallback_types
        else:
            raise ValueError("Plan contains no readable events")
        types.update({"ak15." + name: value for name, value in friend_types.items()})
        types["ak15.hasAK15Friend"] = "bool"
        self.frame = ROOT.NanoTuples.MakeMappedFrame(main, friends, ranges, types)
        for name in friend_types:
            if name not in types:
                self.frame = self.frame.Alias(name, "ak15." + name)
        self.frame = self.frame.Alias("hasAK15Friend", "ak15.hasAK15Friend")
        self.total_events = total

    def dataframe(self):
        return self.frame
