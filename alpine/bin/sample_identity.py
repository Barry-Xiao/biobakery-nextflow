#!/usr/bin/env python3
"""009B-1: sample compatibility identities, not completion certificates.

Call raw FASTQ hashing on a compute node. No writes, scheduling, result reuse,
FASTQ decoding, or changes to the existing plan-only execution gate.
"""
import csv
import hashlib
import io
import os
from pathlib import Path
import re
import stat
import subprocess

import analysis_run as ar
import database_manager as db
import launcher_preflight as lp

SCHEMA = 1
VERSION_FILE = 'biological-processing-version.txt'
FIELDS = ('sample', 'assay', 'read_1', 'read_2')
SCIENCE = ('preprocessing-pilot.json', 'functional-pilot.yaml')
IMAGES = ('preprocess_sif_sha256', 'profile_sif_sha256')
REFERENCE = ('reference_version', 'lock_sha256', 'manifest_sha256')
STAT_FIELDS = ('device', 'inode', 'size_bytes', 'mtime_ns', 'ctime_ns')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def keys(obj, expected, label):
    require(isinstance(obj, dict) and set(obj) == set(expected),
            f'{label}: invalid fields')


def digest(value):
    # Reuse the database manager's canonical JSON representation.
    return db.digest_bytes(db.canonical(value))


def sha256(value, label):
    require(isinstance(value, str) and db.HEX.fullmatch(value) is not None,
            f'{label}: invalid SHA256')


def version(value):
    require(isinstance(value, str) and re.fullmatch(r'[1-9][0-9]*', value),
            'Invalid biological processing version (positive integer string required)')
    return value


def sample_id(value):
    require(isinstance(value, str) and db.NAME.fullmatch(value) and
            value not in ('summary', 'reports'), 'Invalid or reserved sample ID')


def metadata(s):
    require(stat.S_ISREG(s.st_mode) and s.st_size > 0,
            'Input must be a nonempty regular file')
    return dict(zip(STAT_FIELDS, (s.st_dev, s.st_ino, s.st_size,
                                 s.st_mtime_ns, s.st_ctime_ns)))


def fingerprint_file(path):
    """Hash the original file bytes; preserve logical Alpine paths.

    Follow ordinary input aliases/symlinks. Compare the opened descriptor and
    the named path before/after hashing, rejecting replacement or mutation.
    O_NONBLOCK avoids hanging if a regular file is replaced by a FIFO at open.
    """
    path = lp.safe_path(str(path), 'FASTQ path')
    before = metadata(path.stat())
    h = hashlib.sha256()
    n = 0
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as f:
        require(metadata(os.fstat(f.fileno())) == before,
                f'Input changed before hashing: {path}')
        for block in iter(lambda: f.read(4 * 1024 * 1024), b''):
            h.update(block)
            n += len(block)
        require(metadata(os.fstat(f.fileno())) == before and n == before['size_bytes'],
                f'Input changed during hashing: {path}')
    require(metadata(path.stat()) == before, f'Input replaced while hashing: {path}')
    return {'path': str(path), 'sha256': h.hexdigest(), **before}


def input_payload(sample, assay, layout, files):
    sample_id(sample)
    require(assay == 'mgx' and layout in ('PE', 'SE'), 'Invalid assay or library layout')
    keys(files, ('R1', 'R2') if layout == 'PE' else ('R1',), 'Read roles')
    reads = {}
    inodes = set()
    for role, item in files.items():
        keys(item, ('path', 'sha256', *STAT_FIELDS), role)
        require(isinstance(item['path'], str), f'{role}: invalid path')
        lp.safe_path(item['path'], role)
        sha256(item['sha256'], role)
        require(all(type(item[k]) is int for k in STAT_FIELDS) and
                item['size_bytes'] > 0 and item['device'] >= 0 and item['inode'] > 0,
                f'{role}: invalid file metadata')
        inode = (item['device'], item['inode'])
        require(inode not in inodes, 'FASTQ inode reused within sample')
        inodes.add(inode)
        reads[role] = {k: item[k] for k in ('sha256', 'size_bytes')}
    return {'schema_version': SCHEMA, 'sample': sample, 'assay': assay,
            'layout': layout, 'reads': reads}


def input_record(sample, assay, layout, files):
    payload = input_payload(sample, assay, layout, files)
    return {**payload, 'input_identity': digest(payload), 'files': files}


def validate_input(record):
    keys(record, ('schema_version', 'sample', 'assay', 'layout', 'reads',
                  'input_identity', 'files'), 'Input record')
    require(type(record['schema_version']) is int and record['schema_version'] == SCHEMA,
            'Unsupported input identity schema')
    expected = input_record(record['sample'], record['assay'], record['layout'], record['files'])
    require(db.canonical(record) == db.canonical(expected), 'Input identity/record mismatch')
    return record['input_identity']


def check_metadata(record):
    """Cheap check for within-run drift; NOT a substitute for final rehash."""
    validate_input(record)
    for item in record['files'].values():
        require(metadata(Path(item['path']).stat()) == {k: item[k] for k in STAT_FIELDS},
                f'Input metadata changed: {item["path"]}')


def verify_unchanged(record):
    """Rehash after processing, requiring same file identity within this run.

    Cross-run comparison instead uses input_identity, which ignores paths and
    stat metadata. This cannot prove immutability between observations.
    """
    validate_input(record)
    check_metadata(record)
    for item in record['files'].values():
        require(fingerprint_file(item['path']) == item,
                f'Input bytes or metadata changed: {item["path"]}')
    check_metadata(record)
    return record['input_identity']


def collect_inputs(sheet, reads_root):
    """Validate existing full-depth path rules, then hash each FASTQ once.

    Return records keyed by sample ID. No cohort ordering or size enters a
    sample fingerprint. Caller must also run the usual output/mount preflight.
    """
    sheet = lp.safe_path(str(sheet), 'Sample sheet')
    raw = sheet.read_bytes()
    reads, _ = ar.input_paths(sheet, str(reads_root) if reads_root else None, full_depth=True)
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    require(reader.fieldnames == list(FIELDS), 'Invalid sample sheet columns')
    rows = list(reader)
    require(all(set(row) == set(FIELDS) and all(v is not None for v in row.values()) for row in rows),
            'Invalid sample sheet row')
    require([str(p) for p in reads] == [row[k] for row in rows for k in ('read_1', 'read_2') if row[k]],
            'Sample sheet paths changed during validation')
    require(sheet.read_bytes() == raw, 'Sample sheet changed during validation')
    result = {}
    inodes = set()
    for row in rows:
        sample = row['sample']
        require(sample not in result, 'Duplicate sample ID')
        files = {}
        for role, key in (('R1', 'read_1'), ('R2', 'read_2')):
            if row[key]:
                item = fingerprint_file(row[key])
                inode = (item['device'], item['inode'])
                require(inode not in inodes, 'FASTQ inode reused across sample sheet')
                inodes.add(inode)
                files[role] = item
        result[sample] = input_record(sample, row['assay'], 'PE' if row['read_2'] else 'SE', files)
    require(result and sheet.read_bytes() == raw, 'Empty or changed sample sheet')
    for record in result.values():
        check_metadata(record)
    return result


def processing_record(processing_version, science, images, reference):
    """Build compatibility from already verified inputs, not claimed validation.

    No resource settings (including CPU/thread count), paths, Git revision,
    cohort properties or derived-table implementation enter this payload.
    """
    version(processing_version)
    keys(science, SCIENCE, 'Science profile hashes')
    keys(images, IMAGES, 'Container hashes')
    keys(reference, REFERENCE, 'Reference identity')
    require(isinstance(reference['reference_version'], str) and
            re.fullmatch(r'v[1-9][0-9]*', reference['reference_version']), 'Invalid reference version')
    for mapping in (science, images, reference):
        for key, value in mapping.items():
            if key != 'reference_version':
                sha256(value, key)
    payload = {'schema_version': SCHEMA, 'processing_version': processing_version,
               'science': dict(science), 'images': dict(images), 'reference': dict(reference)}
    return {**payload, 'processing_identity': digest(payload)}


def validate_processing(record):
    keys(record, ('schema_version', 'processing_version', 'science', 'images',
                  'reference', 'processing_identity'), 'Processing record')
    require(type(record['schema_version']) is int and record['schema_version'] == SCHEMA,
            'Unsupported processing identity schema')
    expected = processing_record(record['processing_version'], record['science'],
                                 record['images'], record['reference'])
    require(db.canonical(record) == db.canonical(expected), 'Processing identity/record mismatch')
    return record['processing_identity']


def code_audit(repo):
    """Audit all tracked files, including upstream dependencies; not a reuse key."""
    repo = Path(repo)
    commit = ar.git_commit(repo)
    paths = subprocess.check_output(['git', '-C', str(repo), 'ls-files', '-z']).split(b'\0')
    files = {os.fsdecode(p): db.hash_file(repo / os.fsdecode(p)) for p in paths if p}
    require(files and ar.git_commit(repo) == commit, 'Workflow changed during code audit')
    return {'git_commit': commit, 'tracked_files_sha256': files}


def processing_from_snapshot(run, here):
    """Read an existing verified, ready integrated-pilot, plan or executable analysis snapshot.

    Identity only: a plan cannot be executed or certified as a result. Live
    image/reference checks remain the responsibility of existing preflights.
    009C-2 records this version and audit in the execution plan before work.
    """
    run, here = Path(run), Path(here)
    identity = ar.verify(run, here)
    require(identity['mode'] in ('integrated_pilot', *ar.FULL_DEPTH),
            'Requires a complete integrated scientific configuration')
    initial = db.read_json(run/'initial-status.json')[0]
    ready = db.read_json(run/'ready-status.json')[0]
    status = db.read_json(run/'provenance/reference-status.json')[0]
    manifest, manifest_hash = db.read_json(run/'provenance/database-manifest.json')
    require(ready['action'] == 'reuse' and ready['reference'] == status and
            status['state'] == 'ready' and manifest['phase'] == 'sealed',
            'Reference snapshot is not ready and sealed')
    require(status['manifest_sha256'] == manifest_hash and
            status['lock_sha256'] == manifest['lock_sha256'] == identity['files']['reference-lock.yaml'] and
            status['reference_version'] == manifest['reference_version'], 'Reference snapshot identity mismatch')
    prior = initial['reference']
    require(prior['lock_sha256'] == status['lock_sha256'] and
            (prior['state'] != 'ready' or prior['manifest_sha256'] == manifest_hash),
            'Reference identity changed after planning')
    require(ready['profile_sif_sha256'] == initial['profile_sif_sha256'],
            'Profiling image identity changed after planning')
    audit = code_audit(here.parent)
    require(audit['git_commit'] == identity['commit'], 'Workflow changed during processing identity collection')
    version_path = here/'conf'/VERSION_FILE
    raw = version_path.read_bytes()
    require(db.digest_bytes(raw) == audit['tracked_files_sha256'].get('alpine/conf/'+VERSION_FILE),
            'Processing version must be tracked and unchanged')
    record = processing_record(raw.decode('ascii').strip(),
                               {k: identity['files'][k] for k in SCIENCE},
                               {k: initial[k] for k in IMAGES},
                               {k: status[k] for k in REFERENCE})
    return {'processing': record, 'code_audit': audit, 'source_mode': identity['mode']}


def compatible(old_input, new_input, old_processing, new_processing):
    """Compare validated identities only; does NOT authorize result reuse."""
    # Validate all records even when one of the identities is incompatible.
    a, b = validate_input(old_input), validate_input(new_input)
    c, d = validate_processing(old_processing), validate_processing(new_processing)
    return a == b and c == d
