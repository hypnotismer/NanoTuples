"""Prepare per-Mini MC matching metadata once, without opening event files."""

import base64
from collections import defaultdict
import hashlib
import json
import zlib

if __package__:
    from .friend_dbs import complete_lumis, dataset_from_lfn, file_details
    from .mc_friend_scope import catalogue_rows, missing_lumis, nano_catalogue, nano_lumis, scope_report
else:
    from friend_dbs import complete_lumis, dataset_from_lfn, file_details
    from mc_friend_scope import catalogue_rows, missing_lumis, nano_catalogue, nano_lumis, scope_report


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def identity(row):
    return digest([row.get(k) for k in ("logical_file_name", "file_id", "is_file_valid",
                                       "event_count", "file_size", "adler32", "last_modification_date")])


def summary(dbs, dataset):
    rows = dbs.get("filesummaries", dataset=dataset, validFileOnly=1)
    if len(rows) != 1:
        raise RuntimeError(f"Missing or ambiguous DBS summary for {dataset}")
    counts = ("num_file", "num_event", "file_size")
    result = [rows[0][k] for k in (*counts, "num_lumi", "max_ldate")]
    if dataset.endswith("/MINIAODSIM"):
        # Global DBS filesummaries can omit invalid files even with validFileOnly=0.
        blocks = dbs.get("blocksummaries", dataset=dataset)
        if len(blocks) != 1:
            raise RuntimeError(f"Missing or ambiguous DBS block summary for {dataset}")
        result.extend(blocks[0][k] for k in counts)
    return result


def check_inventory(rows, totals, dataset):
    def counts(files):
        return [len(files), sum(r["event_count"] for r in files), sum(r["file_size"] for r in files)]

    valid = [r for r in rows.values() if r["is_file_valid"]]
    if not rows or counts(valid) != totals[:3] or (totals[5:] and counts(rows.values()) != totals[5:]):
        raise RuntimeError(f"Incomplete or changed DBS inventory for {dataset}")


def encode(plan):
    raw = json.dumps(plan, separators=(",", ":")).encode()
    token = base64.urlsafe_b64encode(zlib.compress(raw)).decode().rstrip("=")
    # Unusually large candidate sets can use the existing live lookup path.
    return "v1." + token if len(token) <= 16000 else "live"


def _source_lumis(dbs, sources):
    """Discard verbose DBS rows in batches, retaining only complete run/lumi lists."""
    blocks = defaultdict(dict)
    result = {}
    for name, info in sources.items():
        if info is None:
            result[name] = None
        else:
            blocks[info["block_name"]][name] = info
    groups = list(blocks.values())
    for i in range(0, len(groups), 16):
        batch = {k: v for group in groups[i:i + 16] for k, v in group.items()}
        for name, rows in catalogue_rows(dbs, "filelumis", batch).items():
            result[name] = complete_lumis(rows, sources[name]["event_count"])
    return result


def _shared_sources(lumis):
    """Index only actual intersections, avoiding a quadratic Mini cross product."""
    owner, shared, unknown = {}, defaultdict(set), set()
    for name, pairs in lumis.items():
        if pairs is None:
            unknown.add(name)
            continue
        for pair in pairs:
            first = owner.setdefault(pair, name)
            if first != name:
                shared[pair].update((first, name))
    return shared, unknown


def _direct_candidates(dbs, nanos, parents, missing, submitted, sources):
    direct = defaultdict(set)
    if len(missing) < len(nanos):
        for nano, names in parents.items():
            for name in names:
                direct[name].add(nano)
        # A forward-only conflict must still participate in duplicate detection.
        children = catalogue_rows(dbs, "filechildren", {m: sources[m] for m in submitted})
        for name, rows in children.items():
            for row in rows:
                nano = row["child_logical_file_name"]
                if not nano.startswith("/store/"):
                    raise RuntimeError(f"Invalid filechildren response for {name}")
                if parents.get(nano):
                    direct[name].add(nano)

    return direct


def _fallback_candidates(pairs, orphan_lumis, stamps):
    # Filtered jobs must intersect with the lumis of the actual wanted rows.
    # No list is needed if every source lumi is possible.
    fallback = []
    if orphan_lumis:
        keys = set(pairs)
        for n, covered in orphan_lumis.items():
            if covered is None or keys.issubset(covered):
                fallback.append([n, stamps[n], None])
            elif not keys.isdisjoint(covered):
                fallback.append([n, stamps[n], sorted(keys.intersection(covered))])
    return fallback


def build_plans(dbs, target, submitted):
    """Return one Condor-safe token per selected LFN in this exact Nano version."""
    requested = {dataset_from_lfn(m) for m in submitted}
    totals = {target: summary(dbs, target)}
    nanos, parents, missing = nano_catalogue(dbs, target)
    check_inventory(nanos, totals[target], target)
    parent_datasets = set()
    if missing:
        parent_datasets = {r["parent_dataset"] for r in dbs.get("datasetparents", dataset=target)}
        if any(not d.endswith("/MINIAODSIM") for d in parent_datasets):
            parent_datasets.clear()

    sources = {}
    for dataset in sorted(requested | parent_datasets):
        if not dataset.endswith("/MINIAODSIM"):
            raise ValueError(f"Expected a central MC Mini dataset: {dataset}")
        totals[dataset] = summary(dbs, dataset)
        rows = {r["logical_file_name"]: r for r in
                dbs.get("files", dataset=dataset, detail=1, validFileOnly=0)}
        check_inventory(rows, totals[dataset], dataset)
        if any(r["dataset"] != dataset or dataset_from_lfn(n) != dataset or r["is_file_valid"] not in (0, 1)
               for n, r in rows.items()):
            raise RuntimeError(f"Invalid Mini inventory for {dataset}")
        sources.update(rows)
    for name in submitted:
        if name not in sources or not sources[name]["is_file_valid"]:
            raise RuntimeError(f"Source Mini missing or invalid in DBS: {name}")

    # Keep historical parents, including ones missing from the current inventory.
    registered = {p for ps in parents.values() for p in ps if dataset_from_lfn(p).endswith("/MINIAODSIM")}
    extras = registered - sources.keys()
    details = file_details(dbs, extras)
    sources.update((n, details.get(n)) for n in extras)
    pool = registered | {n for n in sources if dataset_from_lfn(n) in parent_datasets}
    pool_info = [len(pool) - 1, sorted({dataset_from_lfn(n) for n in pool})] if parent_datasets else None

    direct = _direct_candidates(dbs, nanos, parents, missing, submitted, sources)
    lumis = _source_lumis(dbs, sources)
    shared, unknown = _shared_sources(lumis)
    remaining = missing_lumis(dbs, missing, len(nanos)) if missing else {}
    orphan_lumis = {n: nano_lumis(rows, nanos[n]["event_count"]) for n, rows in remaining.items()}
    del remaining
    stamps = {n: identity(row) for n, row in nanos.items()}
    result = {}
    for mini in submitted:
        pairs = lumis[mini]
        if pairs is None:
            result[mini] = "live"
            continue
        possible = set(unknown)
        for pair in pairs:
            possible.update(shared.get(pair, ()))
        possible.discard(mini)
        direct_files = [[n, stamps[n], sorted(parents[n])] for n in sorted(direct[mini])]
        co_parents = {p for n in direct[mini] for p in parents[n]}
        fallback = _fallback_candidates(pairs, orphan_lumis, stamps)
        use_pool = bool(fallback and dataset_from_lfn(mini) in parent_datasets)
        checks = possible.intersection(co_parents)
        if use_pool:
            checks.update(possible.intersection(pool))
        result[mini] = encode(dict(source=identity(sources[mini]), target=target,
                                   summaries=totals, lumis=digest(pairs), counts=[len(nanos), len(missing)],
                                   direct=direct_files, fallback=fallback, checks=sorted(checks),
                                   pool=pool_info if use_pool else None))

    if any(summary(dbs, ds) != stamp for ds, stamp in totals.items()):
        raise RuntimeError(f"DBS inventory changed while preparing {target}, rerun submission")
    return result


def planned_scope(token, dbs, source, selected, raw_pairs, wanted_pairs):
    """Use the snapshot only for the intended files and unchanged DBS summaries."""
    if not token or token == "live":
        return None
    version, data = token.split(".", 1)
    if version != "v1":
        raise ValueError("Unknown MC friend plan version")
    plan = json.loads(zlib.decompress(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))))
    if (set(selected) != {plan["target"]} or identity(source) != plan["source"]
            or digest(sorted(raw_pairs)) != plan["lumis"]
            or any(summary(dbs, ds) != stamp for ds, stamp in plan["summaries"].items())):
        return None

    direct = plan["direct"]
    fallback = [item for item in plan["fallback"] if item[2] is None or not wanted_pairs.isdisjoint(item[2])]
    chosen = direct + fallback
    infos = file_details(dbs, [n for n, _, _ in chosen])
    if any(n not in infos or identity(infos[n]) != stamp for n, stamp, _ in chosen):
        return None
    parents = {n: set(names) for n, _, names in direct}
    parents.update({n: set() for n, _, _ in fallback})
    report = scope_report(*plan["counts"], direct, fallback)
    return [infos[n] for n, _, _ in chosen], parents, report, plan
