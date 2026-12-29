#!/usr/bin/env python3
"""009C-1 managed discovery and independent, verified permanent result import.

Compute-node library, not a launcher or a means of executing a plan-only run.
Existing live site/image/reference and mount preflights remain mandatory in the
future controller. No raw writes, cleanup, reflinks, or automatic recovery.
"""
from contextlib import ExitStack, contextmanager
import csv
import fcntl
import os
from pathlib import Path
import shutil

import analysis_run as ar
import database_manager as db
import launcher_preflight as lp
import sample_completion as sc
import sample_identity as si
import sample_reuse as sr

LOCK = 'controller.lock'
RECEIPT = 'reuse-import.json'
# Only currently recognized executable integrated snapshots. Future execution
# modes must be explicitly enabled with their snapshot/validation contracts.
MODES = ('integrated_pilot',)
require = si.require


def protect(paths, roots):
    for root in roots:
        require(root.is_absolute() and root != Path('/'), 'Invalid protected root')
        for path in paths:
            require(not ar.overlap(path, root), f'Run overlaps protected raw directory: {path} / {root}')


def managed(run):
    """Check local ownership metadata without requiring the historical repo."""
    identity, _ = db.read_json(sc.path_in(run, 'run-identity.json'))
    require(identity.get('mode') in MODES, f'Not a managed executable integrated run: {run}')
    files = identity.get('files')
    require(isinstance(files, dict) and set(files) == set(ar.snapshot_files(identity['mode'])),
            f'Invalid managed run identity: {run}')
    # Historical inputs may no longer exist. The immutable path inventory still
    # protects the entire old raw root, not merely the files in a certificate.
    raw, digest = db.read_json(sc.path_in(run, 'input-paths.json'))
    require(digest == files['input-paths.json'], f'Historical path inventory changed: {run}')
    si.keys(raw, ('reads', 'roots', 'reads_root'), 'Protected path inventory')
    require(isinstance(raw['reads'], list) and raw['reads'] and
            isinstance(raw['roots'], list) and raw['roots'] and
            all(isinstance(v, str) and os.path.isabs(v) and os.path.normpath(v) == v
                for v in raw['reads'] + raw['roots']), 'Invalid protected path inventory')
    roots = {Path(p) for p in raw['roots']} | {Path(p).parent for p in raw['reads']}
    if raw['reads_root'] is not None:
        roots.add(lp.safe_path(raw['reads_root'], 'Recorded reads root'))
    protect([run], roots)
    return roots


def historical_roots(run, sample, manifest):
    roots = managed(run)
    for item in manifest['input']['files'].values():
        path = Path(item['path'])
        roots.update((path.parent, path.resolve().parent))
    cert = Path(sc.ROOT)/sample
    receipt_path = run/cert/RECEIPT
    if sr.exists(receipt_path):
        receipt = sc.json_file(run, cert/RECEIPT)
        si.keys(receipt, ('schema_version', 'sample', 'source_run', 'original_run',
                        'original_run_identity_sha256', 'manifest_sha256',
                        'destination_run_identity_sha256', 'current_input',
                        'plan_sha256', 'historical_raw_roots'), 'Reuse receipt')
        require(type(receipt['schema_version']) is int and receipt['schema_version'] == 1 and
                receipt['sample'] == sample and receipt['original_run'] == manifest['source_run'] and
                receipt['original_run_identity_sha256'] == manifest['source_run_identity_sha256'] and
                receipt['manifest_sha256'] == db.hash_file(sc.path_in(run, cert/sc.MANIFEST)) and
                receipt['destination_run_identity_sha256'] == db.hash_file(sc.path_in(run, 'run-identity.json')) and
                si.validate_input(receipt['current_input']) == manifest['input']['input_identity'],
                'Reuse receipt lineage mismatch')
        si.sha256(receipt['plan_sha256'], 'Reuse plan checksum')
        lp.safe_path(receipt['source_run'], 'Recorded source run')
        prior = receipt['historical_raw_roots']
        require(isinstance(prior, list) and prior and all(isinstance(p, str) and
                os.path.isabs(p) and os.path.normpath(p) == p for p in prior), 'Invalid historical raw roots')
        roots.update(Path(p) for p in prior)
        for item in receipt['current_input']['files'].values():
            path = Path(item['path'])
            roots.update((path.parent, path.resolve().parent))
    else:
        require(manifest['source_run_identity_sha256'] == db.hash_file(sc.path_in(run, 'run-identity.json')),
                'Imported certificate is missing its reuse receipt')
    protect([run], roots)
    return roots


def plan_roots(plan, target, roots):
    """All verified candidate lineages, not only selected copies, are protected."""
    protected = set(roots)
    for sample, row in plan['samples'].items():
        for candidate in row['candidates']:
            if candidate['state'] not in ('compatible', 'incompatible'):
                continue
            source = Path(candidate['source_run'])
            cert = Path(sc.ROOT)/sample/sc.MANIFEST
            manifest, digest = db.read_json(sc.path_in(source, cert))
            require(digest == candidate['manifest_sha256'], 'Source certificate changed')
            protected.update(historical_roots(source, sample, manifest))
    protect([target, *(Path(p) for p in plan['source_runs'])], protected)
    return protected


def current_roots(target, inputs, reads_root):
    """Bind input records and full raw-root protections to the target sheet."""
    roots = managed(target)
    sheet = sc.path_in(target, 'samplesheet.csv')
    reads, raw = ar.input_paths(sheet, str(reads_root), full_depth=True)
    require(set(raw) <= roots, 'Target path inventory does not cover current raw roots')
    with sheet.open(newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    require(set(inputs) == {r['sample'] for r in rows}, 'Target sheet/input record mismatch')
    for row in rows:
        record = inputs[row['sample']]
        si.validate_input(record)
        expected = {role: row[key] for role, key in (('R1', 'read_1'), ('R2', 'read_2')) if row[key]}
        require(record['sample'] == row['sample'] and record['assay'] == row['assay'] and
                {k: v['path'] for k,v in record['files'].items()} == expected,
                'Target sheet/input read roles mismatch')
        si.check_metadata(record)
    require(len(reads) == sum(len(r['files']) for r in inputs.values()), 'Input read count mismatch')
    return roots | raw


def discover(run_root, target, roots):
    """Read-only, bounded discovery: direct managed children and default analysis parent."""
    run_root = lp.safe_path(str(run_root), 'RUN_ROOT')
    target = lp.safe_path(str(target), 'Target run')
    protect([run_root, target], roots)
    db.directory(run_root)
    parents = [run_root]
    default = run_root/'analysis'
    if sr.exists(default):
        db.directory(default)
        parents.append(default)
    found = []
    for parent in parents:
        for run in sorted(parent.iterdir()):
            if run == default or run.is_symlink() or not run.is_dir() or ar.overlap(run, target):
                continue
            if not sr.exists(run/sc.ROOT):
                continue
            # An apparently certified run in our managed search scope must
            # have valid ownership metadata; never silently ignore corruption.
            protect([run], roots)
            historical = managed(run)
            protect([target, run_root], historical)
            sc.path_in(run, sc.ROOT, directory=True)
            found.append(run)
    return found


def plan_for_run(inputs, processing, run_root, target, reads_root, source_runs=None):
    """None = automatic; [] = no reuse; explicit paths override discovery."""
    target = lp.safe_path(str(target), 'Target run')
    roots = current_roots(target, inputs, reads_root)
    sources = discover(run_root, target, roots) if source_runs is None else [
        lp.safe_path(str(p), 'Previous run') for p in source_runs]
    for run in sources:
        protect([run], roots)
        protect([target], managed(run))
    plan = sr.plan(inputs, processing, sources, target, collapse_identical=True)
    plan_roots(plan, target, roots)
    return plan


@contextmanager
def lock(run, exclusive, inherited_fd=None):
    """Never create or truncate a historical lock; use controller's existing inode."""
    path = sc.path_in(run, LOCK)
    before = sc.signature(path)
    fd = inherited_fd if inherited_fd is not None else os.open(
        path, (os.O_RDWR if exclusive else os.O_RDONLY) | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        require((st.st_dev, st.st_ino) == before[:2] and sc.signature(path) == before,
                f'Controller lock changed: {run}')
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(f'Run is locked by an active controller: {run}') from exc
        require(sc.signature(path) == before, f'Controller lock replaced: {run}')
        yield
        require(sc.signature(path) == before, f'Controller lock changed: {run}')
    finally:
        # The inherited controller descriptor belongs to the caller. Do not
        # unlock it (flock is attached to the open file description).
        if inherited_fd is None:
            os.close(fd)


def destination(run, relative, create=False, protected=()):
    """Refuse links and existing destination files; no overwrite or deletion."""
    parts = db.relative(str(relative)).parts
    db.directory(run)
    protect([run], protected)
    parent = run
    for part in parts[:-1]:
        child = parent/part
        if not sr.exists(child):
            if create:
                child.mkdir(mode=0o700)
                db.sync_dir(parent)
        if sr.exists(child):
            db.directory(child)
            protect([child], protected)
        parent = child
    path = parent/parts[-1]
    require(not sr.exists(path), f'Import destination already exists: {path}')
    return path


def copy_exact(source, target, expected):
    """Exclusive independent byte copy, verifying both source and destination."""
    before = sc.signature(source)
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as src:
        st = os.fstat(src.fileno())
        require((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) == before,
                f'Source replaced before import: {source}')
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb') as out:
            shutil.copyfileobj(src, out, length=4*1024*1024)
            out.flush(); os.fsync(out.fileno())
    db.sync_dir(target.parent)
    require(sc.signature(source) == before and sc.file_record(target) == expected,
            f'Imported file integrity mismatch: {target}')
    require(not source.samefile(target), 'Import must be independent')


def import_plan(plan, inputs, snapshot, here, reads_root, *, target_lock_fd=None):
    """Replan under source/target locks; verify independent copies; marker last.

    A trusted compute-node caller must first validate live site, mounts, images
    and reference state. Only executable integrated snapshots are accepted;
    this increment is not wired to the existing public-data pilot controller.
    A failure leaves partial pipeline-owned files for explicit recovery. No
    source or destination data are removed; do not retry over partial outputs.
    """
    target = lp.safe_path(plan['target_run'], 'Target run')
    sources = [lp.safe_path(p, 'Previous run') for p in plan['source_runs']]
    require(snapshot['source_mode'] in MODES, 'Plan-only snapshot cannot import results')
    roots = current_roots(target, inputs, reads_root)
    require(not any(ar.overlap(target, s) for s in sources), 'Source overlaps target')
    for source in sources:
        protect([source], roots)
        protect([target], managed(source))
    with ExitStack() as stack:
        stack.enter_context(lock(target, True, target_lock_fd))
        for source in sorted(sources):
            stack.enter_context(lock(source, False))
        require(si.processing_from_snapshot(target, here) == snapshot, 'Target processing snapshot changed')
        roots = current_roots(target, inputs, reads_root)
        for source in sources:
            protect([source], roots)
            protect([target], managed(source))
        fresh = sr.plan(inputs, snapshot['processing'], sources, target, collapse_identical=True)
        require(fresh == plan, 'Reuse plan changed; create a new plan before importing')
        protected = plan_roots(fresh, target, roots)
        # Preflight every selected sample before writing any files. Source and
        # target locks also exclude cooperating controllers and later cleanup.
        jobs = []
        total = 0
        for sample in fresh['reused']:
            selected = fresh['samples'][sample]['selected']
            source = Path(selected['source_run'])
            cert = Path(sc.ROOT)/sample
            manifest = sc.verify(source, sample)
            mp = sc.path_in(source, cert/sc.MANIFEST)
            mrecord = sc.file_record(mp)
            require(mrecord['sha256'] == selected['manifest_sha256'], 'Source certificate changed')
            marker = sc.json_file(source, cert/sc.READY)
            require(marker['manifest_sha256'] == mrecord['sha256'], 'Source marker changed')
            require(not sr.exists(target/cert), f'Import certificate directory already exists: {target/cert}')
            files = {**manifest['files'], str(cert/sc.MANIFEST): mrecord}
            for relative in [*files, str(cert/RECEIPT), str(cert/sc.READY)]:
                destination(target, relative, protected=protected)
            total += sum(r['size_bytes'] for r in files.values())
            jobs.append((sample, source, cert, manifest, marker, files))
        require(shutil.disk_usage(target).free >= total, 'Insufficient filesystem free space for imports (quota may be lower)')
        receipts = {}
        for sample, source, cert, manifest, marker, files in jobs:
            current_roots(target, inputs, reads_root)
            historical = historical_roots(source, sample, manifest)
            protected.update(historical)
            protect([target], protected)
            for relative, record in sorted(files.items()):
                copy_exact(sc.path_in(source, relative), destination(target, relative, True, protected), record)
            # Same manifest bytes/lineage as original; receipt is new and
            # deliberately outside its immutable schema-2 inventory.
            receipt = {'schema_version': 1, 'sample': sample, 'source_run': str(source),
                       'original_run': manifest['source_run'],
                       'original_run_identity_sha256': manifest['source_run_identity_sha256'],
                       'manifest_sha256': marker['manifest_sha256'],
                       'destination_run_identity_sha256': db.hash_file(sc.path_in(target, 'run-identity.json')),
                       'current_input': inputs[sample], 'plan_sha256': fresh['plan_sha256'],
                       'historical_raw_roots': sorted(map(str, historical | roots))}
            db.atomic_json(destination(target, cert/RECEIPT, protected=protected), receipt)
            # No complete marker until permanent files and current raw bytes
            # have been checked, and all manifest evidence remains valid.
            si.verify_unchanged(inputs[sample])
            require(si.processing_from_snapshot(target, here) == snapshot, 'Target processing snapshot changed during import')
            require(sc.json_file(source, cert/sc.READY) == marker and
                    db.hash_file(sc.path_in(source, cert/sc.MANIFEST)) == marker['manifest_sha256'],
                    'Source certificate changed during import')
            sc.validate_manifest(manifest, sample)
            for relative, record in files.items():
                require(sc.file_record(sc.path_in(target, relative)) == record, 'Imported output changed before certification')
            si.check_metadata(inputs[sample])
            db.atomic_json(destination(target, cert/sc.READY, protected=protected), marker)
            require(sc.verify(target, sample) == manifest, 'Imported certificate failed verification')
            receipts[sample] = receipt
        return receipts
