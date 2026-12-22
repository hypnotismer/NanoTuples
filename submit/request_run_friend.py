#!/usr/bin/env python3
"""Prepare checked AK15 friend jobs with the newest usable official Nano."""

from __future__ import annotations

from collections import Counter, defaultdict
import copy
import json
from pathlib import Path
import sys

import request_run as submission

sys.path.insert(0, str(submission.PACKAGE / "python"))
from friend_dbs import DBSReader, dataset_from_lfn, lfn, standard_nano_version
from mc_friend_plan import build_plans


def official_nano_dataset(dataset: str, proxy: Path, selected: str | None = None) -> str:
    """Try registered standard Nano versions newest first, warning on fallback."""
    parts = dataset.strip("/").split("/")
    if len(parts) != 3 or parts[2] not in {"MINIAOD", "MINIAODSIM"}:
        raise ValueError("Friend production requires central MiniAOD; use full/slim for private signal")
    primary, _, tier = parts
    nano_tier = "NANOAOD" if tier == "MINIAOD" else "NANOAODSIM"
    dbs = DBSReader(proxy)
    mini = dbs.get("datasets", dataset=dataset, dataset_access_type="*", detail=1)
    if len(mini) != 1 or mini[0].get("dataset_access_type") != "VALID":
        raise RuntimeError(f"MiniAOD dataset is not VALID in DBS: {dataset}")
    related = {r["child_dataset"] for r in dbs.get("datasetchildren", dataset=dataset)}
    if tier == "MINIAOD":
        for parent in dbs.get("datasetparents", dataset=dataset):
            name = parent["parent_dataset"]
            if name.endswith(("/AOD", "/AODSIM")):
                related.update(r["child_dataset"] for r in dbs.get("datasetchildren", dataset=name))
    families = set()
    for name in related:
        info = standard_nano_version(name)
        fields = name.strip("/").split("/")
        if info and fields[0] == primary and fields[2] == nano_tier:
            families.add(info[0])
    if not families:
        raise RuntimeError(f"DBS has no associated official standard NanoAODv15 series for {dataset}")
    if selected:
        info = standard_nano_version(selected)
        fields = selected.strip("/").split("/")
        if not info or fields[0] != primary or fields[2] != nano_tier or info[0] not in families:
            raise ValueError(f"--official-dataset does not identify an associated standard Nano series: {selected}")
        families = {info[0]}
    if len(families) != 1:
        choices = "\n".join(sorted(families))
        raise RuntimeError("Multiple associated official Nano series exist; choose one with "
                           f"--official-dataset:\n{choices}")
    family = next(iter(families))
    # This is an actual DBS-associated standard series. Query every registered
    # revision of that series; unrelated specialised/statistical samples are
    # outside the query rather than competing version candidates.
    records = dbs.get("datasets", primary_ds_name=primary, processed_ds_name=family + "-v*",
                      data_tier_name=nano_tier, dataset_access_type="*", detail=1)
    candidates = {r["dataset"]: r for r in records
                  if standard_nano_version(r["dataset"]) and
                  standard_nano_version(r["dataset"])[0] == family}
    candidates = sorted(candidates.values(),
                        key=lambda r: standard_nano_version(r["dataset"])[1], reverse=True)
    if not candidates:
        raise RuntimeError(f"DBS has no registered official Nano versions in {family}")
    print(f"Official standard Nano versions for {dataset} (newest first):", flush=True)
    for r in candidates:
        print(f"  v{standard_nano_version(r['dataset'])[1]} {r['dataset_access_type']}: {r['dataset']}", flush=True)
    newest = standard_nano_version(candidates[0]["dataset"])[1]
    rejected = []
    for index, candidate in enumerate(candidates):
        name = candidate["dataset"]
        version = standard_nano_version(name)[1]
        print(f"Checking official Nano v{version}: {name}", flush=True)
        reason = None
        if candidate["dataset_access_type"] != "VALID":
            reason = f"dataset status is {candidate['dataset_access_type']}"
        elif name not in related:
            reason = "not associated with the input MiniAOD production"
        else:
            # A failed DBS request is not evidence that a version is unusable:
            # transport/authentication errors propagate instead of hiding them.
            summaries = dbs.get("filesummaries", dataset=name, validFileOnly=1)
            if len(summaries) != 1 or summaries[0].get("num_file", 0) <= 0:
                reason = "no valid files"
        if reason:
            rejected.append(f"v{version}: {reason}")
            next_step = "trying the previous registered version" if index + 1 < len(candidates) else "no older version remains"
            print(f"WARNING: Cannot use Nano v{version} ({reason}); {next_step}.", flush=True)
            continue
        if rejected:
            print(f"WARNING: Falling back from Nano v{newest} to v{version}: {name}", flush=True)
        if selected and name != selected:
            print(f"NOTICE: --official-dataset selects the series; using available version {name}", flush=True)
        summary = summaries[0]
        print(f"Selected official Nano: {name}; {summary['num_file']} valid files; "
              f"{summary['num_event']} events; DBS production association confirmed", flush=True)
        return name
    raise RuntimeError("No usable official standard Nano after checking every registered version: " +
                       "; ".join(rejected))



def partial_inputs(records: list[dict], datasets: list[str], proxy: Path,
                   mode: str, one_in: int) -> tuple[list[dict], list[str]]:
    """Select full MC files or complete data lumis; never sample events."""
    records = sorted(records, key=lambda item: item["file"][0]["name"])
    wanted = {item["file"][0]["name"] for item in records}
    if len(wanted) != len(records):
        raise ValueError("Duplicate input file in the sample")
    if mode == "mc":
        selected = records[::one_in]
        print(f"MC file index % {one_in} == 0: {len(selected)}/{len(records)} files; "
              f"{sum(int(r['file'][0]['nevents']) for r in selected)} events", flush=True)
        return selected, []

    dbs = DBSReader(proxy)
    totals, counts = Counter(), Counter()
    lumis = {}
    for dataset in datasets:
        blocks = sorted({b["block_name"] for b in dbs.get("blocks", dataset=dataset)})
        print(f"Reading lumi metadata for {dataset}: {len(blocks)} blocks", flush=True)
        for block in blocks:
            for row in dbs.get("filelumis", block_name=block, validFileOnly=1):
                name = row["logical_file_name"]
                if name not in wanted:
                    continue
                run, lumi = int(row["run_num"]), int(row["lumi_section_num"])
                count = row.get("event_count")
                if not isinstance(count, int) or count < 0 or run < 1 or lumi < 1:
                    raise RuntimeError(f"Invalid DBS lumi/event metadata for {name}: {row}")
                totals[name] += count
                if lumi % one_in == 0:
                    counts[name] += count
                    lumis.setdefault(name, set()).add((run, lumi))
    selected, ranges = [], []
    for record in records:
        file = record["file"][0]
        name = file["name"]
        if name not in totals or totals[name] != int(file["nevents"]):
            raise RuntimeError(f"DBS lumi event total for {name}: {totals.get(name)}; "
                               f"filelist expects {file['nevents']}. Refresh/check the filelist.")
        if counts[name] > 0:
            selected.append({**record, "file": [{**file, "nevents": counts[name]}]})
            ranges.append("+".join(f"{run}:{lumi}-{run}:{lumi}"
                                   for run, lumi in sorted(lumis[name])))
    print(f"Data luminosityBlock % {one_in} == 0: {len(selected)}/{len(records)} files; "
          f"{sum(counts.values())}/{sum(totals.values())} events; complete selected lumis", flush=True)
    return selected, ranges


def mc_environment(records, by_mini, proxy):
    names = [lfn(submission.input_uri(r["file"][0]["name"])) for r in records]
    groups = defaultdict(list)
    for name in names:
        groups[by_mini[dataset_from_lfn(name)]].append(name)
    dbs = DBSReader(proxy)
    plans = {}
    for target, selected in groups.items():
        print(f"Preparing DBS metadata for {len(selected)} Mini files against {target}", flush=True)
        plans.update(build_plans(dbs, target, selected))
    tokens = [plans[name] for name in names]
    print(f"MC friend jobs using submission metadata: {len(names) - tokens.count('live')}/{len(names)}",
          flush=True)
    return {"NANO_MC_PLAN": tokens}


def main() -> None:
    parser = submission.make_parser(__doc__)
    parser.add_argument("--save-ak15-index", action="store_true",
                        help="Keep the original jet four-vectors and packed PF indices for retagging")
    parser.add_argument("--official-dataset", help="optional standard Nano series to search, newest version first")
    parser.add_argument("--one-in", type=int,
                        help="data: lumi %% N == 0; MC: sorted file index %% N == 0")
    parser.add_argument("--jdl-dir", type=Path, help="JDL destination, relative to submit/ unless absolute")
    args = parser.parse_args()
    if args.one_in is not None and args.one_in < 2:
        raise ValueError("--one-in must be at least 2")
    if args.one_in and args.events is not None:
        raise ValueError("--one-in requires complete files/lumis; do not combine with --events")
    directory, datasets, mode = submission.read_sample(args)
    if any(len(d.strip("/").split("/")) != 3 or not d.endswith(("/MINIAOD", "/MINIAODSIM"))
           for d in datasets):
        raise ValueError("Friend production requires central MiniAOD; use full/slim for private signal")
    if len({d.rsplit("/", 1)[1] for d in datasets}) != 1:
        raise ValueError("One friend production cannot mix data and MC datasets")
    proxy = submission.generate_x509up()
    by_mini = {d: official_nano_dataset(d, proxy, args.official_dataset) for d in datasets}
    official = sorted(set(by_mini.values()))
    input_args = copy.copy(args)
    if args.one_in:
        input_args.max_files = None
    records = submission.input_records(input_args, directory, proxy)
    ranges = []
    if args.one_in:
        records, ranges = partial_inputs(records, datasets, proxy, mode, args.one_in)
        records = records[:args.max_files]
        ranges = ranges[:args.max_files]
    if not records:
        raise RuntimeError("The selection contains no input events")
    tag = f"-1of{args.one_in}" if args.one_in else ""
    jdl_dir = args.jdl_dir or Path("jdl" + tag.replace("-", "_"))
    if not jdl_dir.is_absolute():
        jdl_dir = submission.SUBMIT / jdl_dir
    # A combined MC sample can select a different exact Nano revision per source.
    target = ",".join(submission.safe_field(d) for d in official)
    if mode == "mc" and len(official) > 1:
        target = [by_mini[dataset_from_lfn(submission.input_uri(r["file"][0]["name"]))] for r in records]
    environment = {"NANO_OFFICIAL_DATASETS": target}
    kind = "friend"
    suffix = "_friend"
    if args.save_ak15_index:
        environment["NANO_SAVE_AK15_INDEX"] = "1"
        kind, suffix = "friend-index", "_friend_index"
    if mode == "mc":
        environment.update(mc_environment(records, by_mini, proxy))
    submission.write_jdl(args, records, proxy, mode,
                         executable=submission.SUBMIT / f"run-{mode}-2024-friend.sh",
                         product="CustomizedNanoAOD-" + kind + tag, suffix=suffix,
                         log_subdir=kind + tag, jdl_dir=jdl_dir,
                         extra_arguments={"LUMIS": ranges} if ranges else None,
                         environment=environment,
                         label=kind + tag)


if __name__ == "__main__":
    submission.cli(main)
