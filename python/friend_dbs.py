"""Global DBS queries used by friend submission and MC workers."""

import json
from pathlib import Path
import re
import ssl
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


class DBSReader:
    """Read the current global DBS catalogue with a grid proxy."""

    def __init__(self, proxy: Path):
        self.context = ssl.create_default_context()
        self.context.load_verify_locations(capath="/etc/grid-security/certificates")
        self.context.load_cert_chain(str(proxy))

    def get(self, api: str, **params) -> list[dict]:
        url = "https://cmsweb.cern.ch:8443/dbs/prod/global/DBSReader/" + api + "?" + urlencode(params, doseq=True)
        try:
            with urlopen(Request(url, headers={"Accept": "application/json"}),
                         context=self.context, timeout=60) as response:
                result = json.load(response)
        except (OSError, ValueError) as error:
            raise RuntimeError(f"DBS query failed for {api} {params}: {error}") from error
        if not isinstance(result, list):
            raise RuntimeError(f"Unexpected DBS response for {api} {params}")
        return result


def lfn(path: str) -> str:
    path = urlsplit(path).path if path.startswith("root://") else path
    return "/" + path.lstrip("/")


def uri(path: str, redirector: str) -> str:
    return redirector.rstrip("/") + "/" + path if path.startswith("/store/") else path


def dataset_from_lfn(path: str) -> str:
    parts = lfn(path).strip("/").split("/")
    if len(parts) < 7 or parts[:2] not in (["store", "mc"], ["store", "data"]):
        return ""
    return f"/{parts[3]}/{parts[2]}-{parts[5]}/{parts[4]}"


def standard_nano_version(dataset: str):
    """Identify a standard NanoAODv15 series and numeric processing version."""
    parts = dataset.strip("/").split("/")
    if len(parts) != 3:
        return None
    processing, tier = parts[1:]
    if tier == "NANOAODSIM":
        match = re.fullmatch(r"(.+NanoAODv15-[0-9]+X_[^-]+)-v([0-9]+)", processing)
    elif tier == "NANOAOD":
        match = re.fullmatch(r"(Run[0-9]{4}[A-Z]-MINIv[0-9]+NANOv15)-v([0-9]+)", processing)
    else:
        return None
    return (match[1], int(match[2])) if match else None


def file_rows(dbs, api, names, **params):
    """Group unfiltered DBS rows by requested LFN, including historical parents."""
    names = sorted(set(names))
    result = {name: [] for name in names}
    # Repeated GET parameters work on the global DBS Reader. Bound the URL size.
    for start in range(0, len(names), 16):
        batch = names[start:start + 16]
        for row in dbs.get(api, logical_file_name=batch, validFileOnly=0, **params):
            name = row["logical_file_name"]
            if name not in batch:
                raise RuntimeError(f"Unexpected LFN from DBS {api}: {name}")
            result[name].append(row)
    return result


def file_details(dbs, names):
    details = {}
    for name, rows in file_rows(dbs, "files", names, detail=1).items():
        if not rows:
            continue
        if len(rows) != 1:
            raise RuntimeError(f"Conflicting DBS file metadata for {name}")
        row = rows[0]
        if (row["dataset"] != dataset_from_lfn(name) or row["is_file_valid"] not in (0, 1)
                or not isinstance(row["event_count"], int) or row["event_count"] < 0):
            raise RuntimeError(f"Invalid DBS file metadata for {name}")
        details[name] = row
    return details


def relatives(dbs, api, name, field):
    rows = dbs.get(api, logical_file_name=name)
    if any(row["logical_file_name"] != name or not row[field].startswith("/store/") for row in rows):
        raise RuntimeError(f"Inconsistent DBS {api} response for {name}")
    return {row[field] for row in rows}


def direct_nanos(dbs, mini, selected):
    for dataset in selected:
        if not (re.fullmatch(r"/[\w-]+/[\w-]+/NANOAODSIM", dataset) and standard_nano_version(dataset)):
            raise ValueError(f"Expected an exact standard MC NanoAODv15 dataset/version: {dataset}")
    related = {r["child_dataset"] for r in dbs.get("datasetchildren", dataset=dataset_from_lfn(mini))}
    targets = related.intersection(selected)
    if len(targets) > 1:
        raise ValueError(f"Select one directly produced Nano dataset/version for {mini}: {sorted(targets)}")
    if not targets:
        return []
    children = relatives(dbs, "filechildren", mini, "child_logical_file_name")
    names = sorted(n for n in children if dataset_from_lfn(n) in targets)
    info = file_details(dbs, names)
    if set(info) != set(names):
        raise RuntimeError(f"Incomplete DBS file metadata for target Nano children of {mini}")
    return [info[name] for name in names if info[name]["is_file_valid"]]


def complete_lumis(rows, events):
    """A negative lumi lookup is evidence only after accounting for the whole file."""
    lumis = set()
    total = 0
    for row in rows:
        run, lumi, count = (row.get(k) for k in ("run_num", "lumi_section_num", "event_count"))
        if not all(type(x) is int for x in (run, lumi, count)):
            return None
        if not (0 < run <= 0xffffffff and 0 < lumi <= 0xffffffff and count >= 0):
            return None
        pair = (run << 32) | lumi
        if pair in lumis:
            return None
        lumis.add(pair)
        total += count
    return sorted(lumis) if rows and total == events else None
