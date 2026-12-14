"""Build an MC matching scope from live DBS metadata inside one Mini job."""

from concurrent.futures import ThreadPoolExecutor


if __package__:
    from .friend_dbs import (complete_lumis, dataset_from_lfn, file_details,
                            relatives, standard_nano_version)
else:
    from friend_dbs import (complete_lumis, dataset_from_lfn, file_details,
                           relatives, standard_nano_version)


def block_rows(dbs, api, files):
    """Query each exact block once; filter invalid/unrequested Nano rows locally."""
    blocks = sorted({row['block_name'] for row in files.values()})
    def query(block):
        params = {'block_name': block}
        if api == 'filelumis':
            params['validFileOnly'] = 0
        return dbs.get(api, **params)
    grouped = {name: [] for name in files}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for block, rows in zip(blocks, pool.map(query, blocks)):
            for row in rows:
                name = row['logical_file_name']
                if name not in files:
                    continue
                if files[name]['block_name'] != block:
                    raise RuntimeError(f'Unexpected DBS block for {name}')
                grouped[name].append(row)
    return grouped


def nano_lumis(rows, events):
    """Use full DBS Nano lumis; absent/all-zero event counts are placeholders."""
    if not rows:
        return None
    if any(row.get("event_count") not in (None, 0) for row in rows):
        return complete_lumis(rows, events)
    pairs = set()
    for row in rows:
        run, lumi = row.get("run_num"), row.get("lumi_section_num")
        if not (type(run) is int and type(lumi) is int and
                0 < run <= 0xffffffff and 0 < lumi <= 0xffffffff):
            return None
        pair = (run << 32) | lumi
        if pair in pairs:
            return None
        pairs.add(pair)
    return pairs


def lumi_candidates(files, lumis, pairs):
    selected = []
    for name, info in files.items():
        complete = nano_lumis(lumis[name], info['event_count'])
        # Missing or inconsistent lumi metadata cannot rule out a file.
        if complete is None or not pairs.isdisjoint(complete):
            selected.append(info)
    return selected


def matching_scope(dbs, mini, selected, values):
    related = {r['child_dataset'] for r in dbs.get('datasetchildren', dataset=dataset_from_lfn(mini))}
    targets = related.intersection(selected)
    if len(targets) > 1:
        raise ValueError('Select one exact directly associated MC Nano dataset/version')
    if not targets:
        return [], {}, None, {}
    target = targets.pop()
    if not target.endswith('/NANOAODSIM') or not standard_nano_version(target):
        raise ValueError(f'Expected an exact standard MC NanoAODv15 dataset: {target}')
    source_datasets = {r['parent_dataset'] for r in dbs.get('datasetparents', dataset=target)}
    if (dataset_from_lfn(mini) not in source_datasets or
            any(not d.endswith('/MINIAODSIM') for d in source_datasets)):
        return [], {}, None, {'matching_scope': 'unverified_dataset_parents'}

    nano_files = {r['logical_file_name']: r for r in
                  dbs.get('files', dataset=target, detail=1, validFileOnly=1)}
    if any(r['dataset'] != target or r['is_file_valid'] != 1 for r in nano_files.values()):
        raise RuntimeError('Invalid target Nano inventory from DBS')
    parent_rows = block_rows(dbs, 'fileparents', nano_files)
    parents = {name: {r['parent_logical_file_name'] for r in rows}
               for name, rows in parent_rows.items()}
    absent = sum(not p for p in parents.values())
    report = {'matching_scope': 'direct_file_parents', 'catalogue_nano_files': len(nano_files),
              'nano_files_without_parents': absent, 'source_datasets': sorted(source_datasets)}
    if not absent:
        children = relatives(dbs, 'filechildren', mini, 'child_logical_file_name')
        return [r for name, r in sorted(nano_files.items())
                if mini in parents[name] or name in children], parents, None, report

    # Any missing Nano edge can hide a second matching official entry. Check the
    # whole fixed target pool, excluding files only with complete lumi metadata.
    pairs = {(int(v['run']) << 32) | int(v['luminosityBlock']) for v in values}
    candidates = lumi_candidates(nano_files, block_rows(dbs, 'filelumis', nano_files), pairs)
    sources = {}
    for dataset in sorted(source_datasets):
        rows = dbs.get('files', dataset=dataset, detail=1, validFileOnly=0)
        if not rows:
            raise RuntimeError(f'Empty parent Mini inventory for {dataset}')
        for row in rows:
            if row['dataset'] != dataset or row['is_file_valid'] not in (0, 1):
                raise RuntimeError('Invalid source Mini inventory from DBS')
            sources[row['logical_file_name']] = row
    if mini not in sources:
        raise RuntimeError('Current Mini is missing from the parent dataset inventory')
    # A registered historical parent must also be accounted for, even when the
    # current dataset listing omits it. Unresolved ones remain unknown sources.
    extras = {p for names in parents.values() for p in names
              if dataset_from_lfn(p).endswith('/MINIAODSIM') and p not in sources}
    extra_details = file_details(dbs, extras)
    sources.update({name: extra_details.get(name) for name in extras})
    report['matching_scope'] = 'dataset_parent_lumis'
    return candidates, parents, sources, report
