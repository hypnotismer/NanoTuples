#!/usr/bin/env python3
"""Prepare full customized NanoAOD jobs and share submission I/O helpers."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

PACKAGE = Path(__file__).resolve().parents[1]
SUBMIT = Path(__file__).resolve().parent
SAMPLES = PACKAGE / "samples"
X509UP = SUBMIT / "x509up"
OUTPUT_ROOT = "root://cceos.ihep.ac.cn:1094//store/user/zkou"
SAFE_FIELD = re.compile(r"^[A-Za-z0-9_./:+-]+$")
GIT_BRANCH = "nanov15-finetune-xggg"


def code_revision() -> str:
    """Require committed, published production code before pinning a JDL."""
    git = ["git", "-C", str(PACKAGE)]
    paths = ["python", "plugins", "interface", "src", "data",
             ":(glob)submit/run*.sh", ":(glob)submit/request_run*.py"]
    dirty = subprocess.run([*git, "diff", "--quiet", "HEAD", "--", *paths]).returncode
    untracked = subprocess.check_output(
        [*git, "ls-files", "--others", "--exclude-standard", "--", *paths], text=True,
    ).strip()
    if dirty or untracked:
        raise RuntimeError("Production code has uncommitted changes; commit and push before generating JDLs")
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    remote = subprocess.check_output(
        [*git, "ls-remote", "origin", f"refs/heads/{GIT_BRANCH}"], text=True,
    ).split()
    if not remote or remote[0] != revision:
        raise RuntimeError(f"Local HEAD {revision} differs from GitHub {GIT_BRANCH}; synchronize before generating JDLs")
    return revision


def safe_field(value: str) -> str:
    if not SAFE_FIELD.fullmatch(value):
        raise ValueError(f"Unsupported character in Condor queue value: {value!r}")
    return value


def input_uri(name: str) -> str:
    if name.startswith("file:"):
        name = name[5:]
    if name.startswith("/store/"):
        name = "root://cms-xrd-global.cern.ch/" + name
    if not name.startswith("root://"):
        raise ValueError(f"Expected an LFN or root:// file path: {name}")
    return safe_field(name)


def generate_x509up() -> Path:
    valid = subprocess.run(
        ["voms-proxy-info", "-file", str(X509UP), "-exists"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0
    if not valid and subprocess.run([str(SUBMIT / "x509up-gen")]).returncode:
        raise RuntimeError("error generating x509 user proxy")
    return X509UP


def scan_dataset(dataset: str, proxy: Path) -> list[dict]:
    if dataset.startswith("file:"):
        dataset = dataset[5:]
    records = []
    if dataset.startswith("root://"):
        url = urlsplit(dataset)
        server = f"root://{url.netloc}"
        result = subprocess.run(
            ["xrdfs", server, "ls", url.path], check=True, text=True, capture_output=True,
            env={**os.environ, "X509_USER_PROXY": str(proxy)},
        )
        for line in result.stdout.splitlines():
            path = line.strip()
            if path.endswith(".root"):
                name = path if path.startswith("root://") else server + "//" + path.lstrip("/")
                records.append({"file": [{"name": name}]})
    else:
        if not dataset.startswith("/"):
            raise ValueError(f"Expected a DAS dataset or root:// directory: {dataset}")
        query = f"file dataset={dataset} instance=prod/global | grep file.name,file.nevents"
        result = subprocess.run(
            ["dasgoclient", "-query", query, "-limit=0"],
            text=True, capture_output=True,
            env={**os.environ, "X509_USER_PROXY": str(proxy)},
        )
        if result.returncode or not result.stdout.strip():
            result = subprocess.run(
                ["dasgoclient", "-query", f"file dataset={dataset} instance=prod/global | grep file.name", "-limit=0"],
                check=True, text=True, capture_output=True,
                env={**os.environ, "X509_USER_PROXY": str(proxy)},
            )
        for line in result.stdout.splitlines():
            fields = line.split()
            if not fields or not fields[0].startswith("/store/"):
                raise ValueError(f"Unexpected DAS file row: {line!r}")
            file = {"name": fields[0]}
            if len(fields) > 1:
                try:
                    file["nevents"] = int(fields[1])
                except ValueError:
                    pass
            records.append({"file": [file]})
    if not records:
        raise RuntimeError(f"No ROOT files found for {dataset}")
    return records


def sample_files(directory: Path, proxy: Path, force: bool = False) -> list[dict]:
    path = directory / "filelist"
    if path.is_file() and not force:
        return json.loads(path.read_text())
    dataset_file = directory / "dataset"
    datasets = [line.strip() for line in dataset_file.read_text().splitlines() if line.strip()]
    if not datasets:
        raise ValueError(f"Empty dataset file: {dataset_file}")
    records = []
    for dataset in datasets:
        print(f"Scanning {dataset}")
        records.extend(scan_dataset(dataset, proxy))
    temporary = directory / "filelist.tmp"
    temporary.write_text(json.dumps(records, separators=(",", ":")) + "\n")
    temporary.replace(path)
    return records


def count_events(name: str) -> int:
    import uproot

    with uproot.open(input_uri(name), timeout=30) as root_file:
        return int(root_file["Events"].num_entries)


def fill_nevents(directory: Path, records: list[dict], proxy: Path) -> None:
    missing = [item["file"][0] for item in records if item["file"][0].get("nevents", -1) < 0]
    if not missing:
        return

    previous_proxy = os.environ.get("X509_USER_PROXY")
    os.environ["X509_USER_PROXY"] = str(proxy)
    try:
        with concurrent.futures.ProcessPoolExecutor(max_workers=16) as pool:
            for start in range(0, len(missing), 200):
                batch = missing[start:start + 200]
                futures = {pool.submit(count_events, record["name"]): record for record in batch}
                errors = []
                for future in concurrent.futures.as_completed(futures):
                    record = futures[future]
                    try:
                        record["nevents"] = future.result()
                        print(f"{record['name']}: {record['nevents']} Events", flush=True)
                    except Exception as error:
                        print(f"Failed to count Events: {record['name']}: {error}", flush=True)
                        errors.append(f"{record['name']}: {error}")
                path = directory / "filelist"
                temporary = directory / "filelist.tmp"
                temporary.write_text(json.dumps(records, separators=(",", ":")) + "\n")
                temporary.replace(path)
                if errors:
                    raise RuntimeError("Could not read Events in " + "; ".join(errors[:3]))
    finally:
        if previous_proxy is None:
            os.environ.pop("X509_USER_PROXY", None)
        else:
            os.environ["X509_USER_PROXY"] = previous_proxy


def make_parser(description: str = "Prepare full customized NanoAOD jobs") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("datasetname", help="directory name under samples/")
    parser.add_argument("prepid", help="directory name under samples/<datasetname>/")
    parser.add_argument("--events", type=int, help="maximum events per file")
    parser.add_argument("--max-files", type=int)
    parser.add_argument("--nolog", action="store_true", help="use Run 2 overwritten log names")
    return parser


def read_sample(args) -> tuple[Path, list[str], str]:
    if any(value in {"", ".", ".."} or "/" in value for value in (args.datasetname, args.prepid)):
        raise ValueError("datasetname and prepid must be sample directory names")
    if args.events is not None and args.events < 1:
        raise ValueError("--events must be positive")
    if args.max_files is not None and args.max_files < 1:
        raise ValueError("--max-files must be positive")
    safe_field(args.datasetname)
    safe_field(args.prepid)
    directory = SAMPLES / args.datasetname / args.prepid
    dataset_file = directory / "dataset"
    if not dataset_file.is_file():
        raise FileNotFoundError(dataset_file)
    datasets = [line.strip() for line in dataset_file.read_text().splitlines() if line.strip()]
    if not datasets:
        raise ValueError(f"Empty dataset file: {dataset_file}")
    mode = "data" if all(d.endswith("/MINIAOD") for d in datasets) else "mc"
    return directory, datasets, mode


def input_records(args, directory: Path, proxy: Path) -> list[dict]:
    records = sample_files(directory, proxy)
    if not records:
        raise RuntimeError(f"Empty filelist: {directory / 'filelist'}")
    fill_nevents(directory, records, proxy)
    return records[:args.max_files]


def write_jdl(args, records: list[dict], proxy: Path, mode: str, *, executable: Path,
              product="CustomizedNanoAOD", suffix="", log_subdir=None,
              environment: dict[str, str] | None = None, label="full",
              jdl_dir: Path | None = None,
              extra_arguments: dict[str, list[str]] | None = None) -> Path:
    environment = {**(environment or {}), "NANO_CODE_COMMIT": code_revision()}
    extra_arguments = extra_arguments or {}
    for name, values in extra_arguments.items():
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name) or len(values) != len(records):
            raise ValueError(f"Invalid additional queue column: {name}")
    output_dir = "/".join((OUTPUT_ROOT, product, "V0", "2024", "Data" if mode == "data" else "MC", args.datasetname, args.prepid))
    logdir = SUBMIT / "log" / args.datasetname / args.prepid
    if log_subdir:
        logdir = logdir / safe_field(log_subdir)
    logdir.mkdir(parents=True, exist_ok=True)
    rows = []
    for index, item in enumerate(records):
        file = item["file"][0]
        name = input_uri(file["name"])
        basename = Path(urlsplit(name).path).name
        nevents = int(file["nevents"])
        if args.events is not None:
            nevents = min(args.events, nevents) if nevents > 0 else args.events
        output = safe_field(output_dir + "/" + basename.replace("MiniAODv6", "CustomizedNanoAODv15"))
        logprefix = logdir / ("overwritten" if args.nolog else Path(basename).stem)
        extras = "".join(", " + safe_field(values[index]) for values in extra_arguments.values())
        rows.append(f"{nevents}, {name}, {output}, {logprefix}{extras}")

    jdl_dir = jdl_dir or SUBMIT / "jdl"
    jdl_dir.mkdir(parents=True, exist_ok=True)
    jdl = jdl_dir / f"{args.datasetname}_{args.prepid}{suffix}.jdl"
    lines = [
        "Universe = vanilla",
        f"Executable = {executable}",
        "",
        '+ProjectName="cms.org.cern"',
        "",
        f"X509UP = {proxy}",
        "NTHREAD = 8",
        "Arguments = $(NEVENT) $(NTHREAD) $(FILEIN) $(FILEOUT)" +
        "".join(f" $({name})" for name in extra_arguments),
        "",
        "request_cpus = 8",
        "request_memory = 4096",
        "use_x509userproxy = True",
        "x509userproxy = $(X509UP)",
        "",
        "on_exit_remove        = (ExitBySignal == False) && (ExitCode == 0)",
        "on_exit_hold          = (ExitBySignal == True) || (ExitCode != 0)",
        'on_exit_hold_reason   = strcat("Job held by ON_EXIT_HOLD due to ", ifThenElse((ExitBySignal == True), strcat("exit signal ", ExitSignal), strcat("exit code ", ExitCode)), ".")',
        "periodic_release      = (NumJobStarts < 3) && ((CurrentTime - EnteredCurrentStatus) > 60*60)",
        "",
        "+MaxRuntime = 4*60*60",
        "",
        "Log    = $(LOGPREFIX).log",
        "Output = $(LOGPREFIX)_1.log",
        "Error  = $(LOGPREFIX)_2.log",
        "",
        "should_transfer_files = YES",
        f"transfer_input_files = {SUBMIT / 'run_nano.sh'}",
        'transfer_output_files = ""',
        "Queue NEVENT, FILEIN, FILEOUT, LOGPREFIX" +
        "".join(", " + name for name in extra_arguments) + " from (",
        *rows,
        ")",
        "",
    ]
    if environment:
        tokens = []
        for key, value in environment.items():
            if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key) or not re.fullmatch(r"[A-Za-z0-9_./:+,\-]+", value):
                raise ValueError(f"Unsupported Condor environment value: {key}={value}")
            tokens.append(f"{key}={value}")
        lines.insert(lines.index("request_cpus = 8"), f'environment = "{" ".join(tokens)}"')
    jdl.write_text("\n".join(lines))
    print(f"Prepared {len(rows)} {mode} {label} job(s): {jdl}")
    print(f"Submit with: condor_submit {os.path.relpath(jdl, SUBMIT)}")
    return jdl


def main() -> None:
    args = make_parser().parse_args()
    directory, _, mode = read_sample(args)
    proxy = generate_x509up()
    records = input_records(args, directory, proxy)
    write_jdl(args, records, proxy, mode, executable=SUBMIT / f"run-{mode}-2024.sh")


def cli(entry) -> None:
    try:
        entry()
    except (ValueError, FileNotFoundError, RuntimeError, subprocess.CalledProcessError, KeyError) as error:
        raise SystemExit(f"error: {error}") from None


if __name__ == "__main__":
    cli(main)
