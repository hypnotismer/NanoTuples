"""Shared DBS queries for MC submission and jobs without a usable plan."""

from concurrent.futures import ThreadPoolExecutor


if __package__:
    from .friend_dbs import (complete_lumis, dataset_from_lfn, file_details, file_rows,
                            relatives, standard_nano_version)
else:
    from friend_dbs import (complete_lumis, dataset_from_lfn, file_details, file_rows,
                           relatives, standard_nano_version)


def catalogue_rows(dbs, api, files):
    """Use exact LFN batches for file relations when that takes fewer requests."""
    blocks = sorted({row['block_name'] for row in files.values()})
    batch_size = 16  # Bound URL length as in friend_dbs.file_rows.
    batches = (len(files) + batch_size - 1) // batch_size
    by_name = api in ('fileparents', 'filechildren') and len(blocks) > batches
    if by_name:
        names = sorted(files)
        selectors = [names[i:i + batch_size] for i in range(0, len(names), batch_size)]
    else:
        selectors = blocks

    def query(selector):
        if by_name:
            return dbs.get(api, logical_file_name=selector)
        params = {'block_name': selector}
        if api == 'filelumis':
            params['validFileOnly'] = 0
        return dbs.get(api, **params)

    grouped = {name: [] for name in files}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for selector, rows in zip(selectors, pool.map(query, selectors)):
            for row in rows:
                name = row['logical_file_name']
                if by_name:
                    if name not in selector:
                        raise RuntimeError(f'Unexpected DBS {api} file: {name}')
                elif name not in files:
                    continue  # e.g. invalid Nano in the same block
                elif files[name]['block_name'] != selector:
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


def nano_catalogue(dbs, target):
    if not target.endswith('/NANOAODSIM') or not standard_nano_version(target):
        raise ValueError(f'Expected an exact standard MC NanoAODv15 dataset: {target}')
    nano_files = {r['logical_file_name']: r for r in
                  dbs.get('files', dataset=target, detail=1, validFileOnly=1)}
    if any(r['dataset'] != target or r['is_file_valid'] != 1 for r in nano_files.values()):
        raise RuntimeError('Invalid target Nano inventory from DBS')
    parent_rows = catalogue_rows(dbs, 'fileparents', nano_files)
    parents = {name: {r['parent_logical_file_name'] for r in rows}
               for name, rows in parent_rows.items()}
    missing = {name: nano_files[name] for name, names in parents.items() if not names}
    return nano_files, parents, missing


def missing_lumis(dbs, missing, total):
    query = catalogue_rows if len(missing) == total else file_rows
    return query(dbs, 'filelumis', missing)


def scope_report(total, missing, direct, fallback):
    scope = 'direct_file_parents'
    if fallback or (missing and missing == total):
        scope = 'mixed' if direct else 'dataset_parent_lumis'
    return {'matching_scope': scope, 'catalogue_nano_files': total,
            'nano_files_without_parents': missing, 'fallback_nano_candidates': len(fallback)}


def matching_scope(dbs, mini, selected, values):
    related = {r['child_dataset'] for r in dbs.get('datasetchildren', dataset=dataset_from_lfn(mini))}
    targets = related.intersection(selected)
    if len(targets) > 1:
        raise ValueError('Select one exact directly associated MC Nano dataset/version')
    if not targets:
        return [], {}, {}
    target = targets.pop()
    nano_files, parents, missing = nano_catalogue(dbs, target)
    direct = []
    if len(missing) < len(nano_files):
        children = relatives(dbs, 'filechildren', mini, 'child_logical_file_name')
        direct = [row for name, row in sorted(nano_files.items())
                  if parents[name] and (mini in parents[name] or name in children)]

    # Only missing edges need a lumi lookup. An overlapping file may contain
    # a second copy of a key even if the direct candidates already cover it.
    fallback = []
    if missing:
        pairs = {(int(v['run']) << 32) | int(v['luminosityBlock']) for v in values}
        fallback = lumi_candidates(missing, missing_lumis(dbs, missing, len(nano_files)), pairs)

    report = scope_report(len(nano_files), len(missing), direct, fallback)
    return direct + fallback, parents, report


def fallback_sources(dbs, mini, target, parents):
    """Expand the Mini pool only for a unique hit in a Nano without file parents."""
    source_datasets = {r['parent_dataset'] for r in dbs.get('datasetparents', dataset=target)}
    if (dataset_from_lfn(mini) not in source_datasets or
            any(not d.endswith('/MINIAODSIM') for d in source_datasets)):
        return {}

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
    return sources
