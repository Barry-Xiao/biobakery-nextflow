#!/usr/bin/env python3
"""009B-3: read-only planning from explicitly selected sample certificates.

A plan is not permission to copy, delete, execute or skip tasks. The future
compute-node caller must hold appropriate run locks and reverify at import.
"""
from pathlib import Path

import analysis_run as ar
import database_manager as db
import launcher_preflight as lp
import sample_completion as sc
import sample_identity as si

SCHEMA = 1


class ReuseError(ValueError):
    """Unsafe, corrupt or ambiguous reuse request; no usable plan returned."""


def exists(path):
    # Unlike lexists(), do not interpret permission failures as absence.
    # Broken symlinks still count as existing and are rejected by path_in.
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def differences(old, current, processing):
    """Explain incompatibility without considering Git or runtime resources."""
    matches = si.compatible(old['input'], current, old['processing'], processing)
    reasons = []
    if old['input']['input_identity'] != current['input_identity']:
        reasons.append('input_identity')
    for key in ('processing_version', 'science', 'images', 'reference'):
        if old['processing'][key] != processing[key]:
            reasons.append(key)
    si.require(matches == (not reasons), 'Compatibility explanation mismatch')
    return reasons


def protect_historical_raw(run, target, record):
    # Prior input paths may have moved. Never require them to be present for
    # certificate verification, but protect their recorded directories as well.
    for item in record['files'].values():
        path = Path(item['path'])
        for parent in (path.parent, path.resolve().parent):
            for root in (run, target):
                si.require(not ar.overlap(root, parent),
                           f'Run overlaps a historical protected raw read directory: {root} / {parent}')


def inspect(run, sample, current, processing, target):
    root = run / sc.ROOT
    dest = root / sample
    try:
        if not exists(root):
            return {'source_run': str(run), 'state': 'missing'}
        sc.path_in(run, sc.ROOT, directory=True)
        if not exists(dest):
            return {'source_run': str(run), 'state': 'missing'}
        sc.path_in(run, Path(sc.ROOT)/sample, directory=True)
        marker = dest / sc.READY
        if not exists(marker):
            # A certificate without its last-written marker is not complete.
            # Never interpret its partial contents as valid or repair them.
            return {'source_run': str(run), 'state': 'incomplete'}
        relative = Path(sc.ROOT)/sample/sc.READY
        before = sc.json_file(run, relative)
        manifest = sc.verify(run, sample)
        after = sc.json_file(run, relative)
        digest = db.hash_file(sc.path_in(run, Path(sc.ROOT)/sample/sc.MANIFEST))
        si.require(before == after and after['manifest_sha256'] == digest,
                   'Certificate changed during reuse inspection')
        protect_historical_raw(run, target, manifest['input'])
        reasons = differences(manifest, current, processing)
        return {'source_run': str(run),
                'state': 'incompatible' if reasons else 'compatible',
                'differences': reasons,
                'manifest_sha256': digest,
                'input_identity': manifest['input']['input_identity'],
                'processing_identity': manifest['processing']['processing_identity'],
                'original_run': manifest['source_run'],
                'original_run_identity_sha256': manifest['source_run_identity_sha256'],
                'file_count': len(manifest['files']),
                'size_bytes': sum(f['size_bytes'] for f in manifest['files'].values())}
    except (OSError, ValueError, db.DatabaseError, lp.PreflightError,
            KeyError, TypeError, AttributeError) as exc:
        raise ReuseError(f'Cannot verify previous result {run} / {sample}: {exc}') from exc


def plan(inputs, processing, source_runs, target_run, *, collapse_identical=False):
    """Return deterministic reused/pending inventories without writing files.

    inputs must be freshly collected by sample_identity.collect_inputs on a
    compute node from the current immutable sheet; processing must come from
    the current verified snapshot. The caller owns live preflights, the full
    protected reads-root checks, locking and revalidation before any import.
    This function only checks current metadata, not a second raw-byte hash.
    """
    si.require(isinstance(inputs, dict) and bool(inputs), 'No requested samples')
    si.validate_processing(processing)
    target = lp.safe_path(str(target_run), 'Target run')
    if exists(target):
        db.directory(target)
    si.require(isinstance(source_runs, (list, tuple)), 'Select previous runs explicitly')
    sources = []
    for value in source_runs:
        run = lp.safe_path(str(value), 'Previous run')
        db.directory(run)
        if ar.overlap(run, target):
            raise ReuseError(f'Previous run overlaps target run: {run} / {target}')
        if any(ar.overlap(run, p) for p in sources):
            raise ReuseError(f'Duplicate or overlapping previous runs: {run}')
        sources.append(run)
    sources.sort(key=str)
    inodes = set()
    for sample, record in inputs.items():
        si.validate_input(record)
        si.require(sample == record['sample'], 'Input record key/sample mismatch')
        si.check_metadata(record)
        for f in record['files'].values():
            inode = (f['device'], f['inode'])
            si.require(inode not in inodes, 'FASTQ inode reused across input records')
            inodes.add(inode)
        for run in [target, *sources]:
            sc.protect_raw(run, record)

    samples = {}
    reused, pending = [], []
    for sample, record in sorted(inputs.items()):
        candidates = [inspect(run, sample, record, processing, target) for run in sources]
        eligible = [c for c in candidates if c['state'] == 'compatible']
        if collapse_identical and eligible:
            # All candidates have already passed full verification. A byte-identical
            # certificate includes original lineage and exact permanent file hashes.
            # Deterministic location preference is not a choice between different results.
            unique = {}
            for candidate in eligible:
                unique.setdefault(candidate['manifest_sha256'], candidate)
            eligible = list(unique.values())
        if len(eligible) > 1:
            raise ReuseError(f'Multiple compatible completed results for {sample}; '
                             'select one explicitly: ' + ', '.join(c['source_run'] for c in eligible))
        selected = eligible[0] if eligible else None
        (reused if selected else pending).append(sample)
        samples[sample] = {'input_identity': record['input_identity'],
                           'action': 'reuse' if selected else 'process',
                           'selected': selected, 'candidates': candidates}
    for record in inputs.values():
        si.check_metadata(record)
    payload = {'schema_version': SCHEMA, 'target_run': str(target),
               'source_runs': [str(run) for run in sources],
               'processing_identity': processing['processing_identity'],
               'samples': samples, 'reused': reused, 'pending': pending}
    return {**payload, 'plan_sha256': si.digest(payload)}
