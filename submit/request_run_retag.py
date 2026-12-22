#!/usr/bin/env python3
"""Prepare one retag job per indexed friend in a sample directory, without DBS."""

import argparse
from pathlib import Path, PurePosixPath
import sys
from urllib.parse import urlsplit

import request_run as submission

sys.path.insert(0, str(submission.PACKAGE / "python"))
from newTagger.ak15_models import MODELS


def input_url(value):
    if value.startswith("root://"):
        return value.rstrip("/")
    if value.startswith("/eos/user/") or value.startswith("/eos/home-"):
        return "root://eosuser.cern.ch/" + value.rstrip("/")
    raise ValueError("Use a root:// URL or an EOS user path for --input")


def prepare(args, proxy):
    source = submission.safe_field(input_url(args.input))
    path = PurePosixPath(urlsplit(source).path)
    sample = path.parent if path.suffix == ".root" else path
    if len(sample.parts) < 3:
        raise ValueError("Select a specific dataset and processing directory")
    dataset, prepid = sample.parts[-2:]
    mode = args.mode or {"MC": "mc", "Data": "data"}.get(sample.parent.parent.name)
    if mode is None:
        raise ValueError("Use --mode mc or --mode data outside the standard Data/MC layout")
    kind = "MC" if mode == "mc" else "Data"
    destination = submission.safe_field(
        f"{args.output.rstrip('/')}/{args.tagger}/V0/2024/{kind}/{dataset}/{prepid}")
    if not destination.startswith("root://"):
        raise ValueError("--output must be a root:// base directory")
    if path.suffix == ".root":
        files = [source]
    else:
        files = sorted(submission.safe_field(r["file"][0]["name"])
                       for r in submission.scan_dataset(source, proxy))
    if not files or len({PurePosixPath(f).name for f in files}) != len(files):
        raise ValueError("No input friends or duplicate output basenames")
    logdir = submission.SUBMIT / "log" / dataset / prepid / "retag" / args.tagger
    logdir.mkdir(parents=True, exist_ok=True)
    directory = submission.SUBMIT / args.jdl_dir
    directory.mkdir(parents=True, exist_ok=True)
    label = f"{dataset}_{prepid}_{args.tagger}"
    if path.suffix == ".root":
        label += "_" + path.stem
    jdl = directory / f"{label}_retag.jdl"
    rows = []
    for name in files:
        target = destination + "/" + PurePosixPath(name).name
        if urlsplit(name).path.lstrip("/") == urlsplit(target).path.lstrip("/"):
            raise ValueError("Retag output would overwrite the input friend")
        rows.append(f"{name}, {target}, {logdir / PurePosixPath(name).stem}")
    header = f"""Universe = vanilla
Executable = {submission.SUBMIT / f'run-{mode}-2024-retag.sh'}
+ProjectName = "cms.org.cern"
NTHREAD = 2
Arguments = $(NTHREAD) $(FILEIN) $(FILEOUT) {args.tagger}
request_cpus = $(NTHREAD)
request_memory = 4096
use_x509userproxy = True
x509userproxy = {proxy}
on_exit_remove = (ExitBySignal == False) && (ExitCode == 0)
on_exit_hold = (ExitBySignal == True) || (ExitCode != 0)
periodic_release = (NumJobStarts < 3) && ((CurrentTime - EnteredCurrentStatus) > 60*60)
+MaxRuntime = 4*60*60
Log = $(LOGPREFIX).log
Output = $(LOGPREFIX)_1.log
Error = $(LOGPREFIX)_2.log
should_transfer_files = YES
transfer_input_files = {submission.SUBMIT / 'run_retag.sh'}
transfer_output_files = ""
Queue FILEIN, FILEOUT, LOGPREFIX from (
"""
    jdl.write_text(header + "\n".join(rows) + "\n)\n")
    print(f"Prepared {len(rows)} {mode} retag job(s): {jdl}")
    return jdl


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="One indexed friend or one sample directory")
    parser.add_argument("--tagger", choices=sorted(MODELS), required=True)
    parser.add_argument("--mode", choices=["data", "mc"])
    parser.add_argument("--output", default=submission.OUTPUT_ROOT + "/CustomizedNanoAOD-retag",
                        help="XRootD base directory above the tagger and V0/2024 layout")
    parser.add_argument("--jdl-dir", type=Path, default=Path("jdl_retag"))
    prepare(parser.parse_args(), submission.generate_x509up())


if __name__ == "__main__":
    submission.cli(main)
