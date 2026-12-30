#!/usr/bin/env python3
"""009C-4-1: read-only managed-run recovery and storage audit.

No deletion, moves, writes, scheduler operations or in-place resume. This
report is NOT deletion authorization. Run on a compute node for full hashes.
"""
import argparse
import csv
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys

import analysis_execution as ex
import analysis_run as ar
import cohort_aggregation as ca
import database_manager as db
import launcher_preflight as lp
import sample_completion as sc
import sample_identity as si
import sample_import as imp
import sample_reuse as sr

require = si.require
# Only known run-local temporary areas; never traverse results, raw, source
# runs, references, global caches or arbitrary directories.
PHASES = ('mount-probe', 'preprocessing', 'analysis', 'cohort-qc', 'cohort-functional')
GROUPS = ('profiling-inputs', ex.STAGED, ca.STAGE, *(p+'/work' for p in PHASES))


def snapshot(run):
    roots = imp.managed(run)
    identity = sc.json_file(run, 'run-identity.json')
    require(identity['mode'] in ar.EXECUTABLE_ANALYSIS, 'Only managed executable analysis runs are supported')
    for name, digest in identity['files'].items():
        require(db.hash_file(sc.path_in(run, name)) == digest, f'Run snapshot changed: {name}')
    # Parse, never execute, historical shell settings. No dependency on live
    # site.env, current Git revision or existence of historical images.
    settings = {}
    for line in sc.path_in(run, 'settings.env').read_text().splitlines():
        fields = shlex.split(line)
        require(len(fields) == 2 and fields[0] == 'export' and '=' in fields[1], 'Invalid historical settings')
        key, value = fields[1].split('=', 1)
        require(key in ar.SETTINGS and key not in settings, 'Invalid/duplicate historical setting')
        settings[key] = value
    require(set(settings) == set(ar.SETTINGS), 'Incomplete historical settings')
    protected = roots | {lp.safe_path(identity['repo'], 'Recorded repository')}
    for key in ('DB_ROOT', 'PROFILE_SIF', 'PREPROCESS_SIF'):
        protected.add(lp.safe_path(settings[key], key))
    imp.protect([run], protected)
    with sc.path_in(run, 'samplesheet.csv').open(newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        require(reader.fieldnames == list(si.FIELDS), 'Invalid original sample sheet')
        ids = [r['sample'] for r in reader]
    require(ids and len(ids) == len(set(ids)), 'Invalid sample inventory')
    for sample in ids:
        si.sample_id(sample)
    return ids, protected


def sample_states(run, ids, protected, final_manifest=None):
    states, certs = {}, {}
    root = run/sc.ROOT
    if sr.exists(root):
        sc.path_in(run, sc.ROOT, directory=True)
        require({p.name for p in root.iterdir()} <= set(ids), 'Unexpected sample certificate directory')
    for sample in ids:
        rel = Path(sc.ROOT)/sample
        if not sr.exists(run/rel):
            states[sample] = 'missing'
        else:
            sc.path_in(run, rel, directory=True)
            if not sr.exists(run/rel/sc.READY):
                states[sample] = 'incomplete'
            else:
                # verify_final already fully hashed every sample in a complete
                # cohort; do not repeat those potentially multi-GB reads.
                if final_manifest is None:
                    manifest = sc.verify(run, sample)
                else:
                    manifest, digest = db.read_json(sc.path_in(run, rel/sc.MANIFEST))
                    require(digest == final_manifest['certificates'][sample], 'Sample certificate changed during audit')
                certs[sample] = manifest
                protected.update(imp.historical_roots(run, sample, manifest))
                states[sample] = 'certified'
    imp.protect([run], protected)
    return states, certs


def mount_points():
    """Linux mountinfo includes bind mounts even when device IDs match."""
    paths = set()
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        fields = line.split()
        require(len(fields) > 6 and '-' in fields, 'Invalid Linux mountinfo')
        value = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), fields[4])
        paths.add(Path(value))
    require(Path('/') in paths, 'Incomplete mount inventory')
    return paths


def tree_size(run, relative, mounts):
    """Metadata only, no symlink traversal or reads of temporary file bytes.

    Open directories by descriptor with O_NOFOLLOW, so replacing a directory
    with a symlink cannot turn this walk into a traversal of its target.
    """
    root = run/relative
    sc.path_in(run, relative, directory=True)
    base = root.resolve()
    device = run.stat().st_dev
    result = {'regular_files': 0, 'logical_bytes': 0, 'allocated_bytes_estimate': 0,
              'linked_entries': 0, 'hardlinked_entries': 0, 'blocked': []}
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def walk(fd, path):
        if path in mounts or os.fstat(fd).st_dev != device:
            result['blocked'].append(str(path.relative_to(base)) or '.')
            return
        with os.scandir(fd) as entries:
            for item in entries:
                p = path/item.name
                s = item.stat(follow_symlinks=False)
                if stat.S_ISLNK(s.st_mode):
                    result['linked_entries'] += 1
                elif p in mounts or s.st_dev != device:
                    result['blocked'].append(str(p.relative_to(base)))
                elif stat.S_ISDIR(s.st_mode):
                    child = os.open(item.name, flags, dir_fd=fd)
                    try:
                        t = os.fstat(child)
                        require((t.st_dev,t.st_ino)==(s.st_dev,s.st_ino), 'Directory changed during audit')
                        walk(child, p)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(s.st_mode):
                    if s.st_nlink != 1:
                        result['hardlinked_entries'] += 1
                    else:
                        result['regular_files'] += 1
                        result['logical_bytes'] += s.st_size
                        result['allocated_bytes_estimate'] += s.st_blocks*512
                else:
                    result['blocked'].append(str(p.relative_to(base)))
    # Open each component below the verified run without following links.
    fd = os.open(run, flags)
    try:
        for part in Path(relative).parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd); fd = child
        # Never open a nested mounted tree for enumeration.
        if any(p == base or p in base.parents for p in mounts if p != run.resolve() and run.resolve() in p.parents):
            result['blocked'].append('.')
        else:
            walk(fd, base)
    finally:
        os.close(fd)
    result['blocked'].sort()
    return result


def trace_state(run, phase):
    rel = f'{phase}/reports/trace.tsv'
    if not sr.exists(run/rel):
        return 'missing'
    with sc.path_in(run, rel).open(newline='') as f:
        reader = csv.DictReader(f, delimiter='\t')
        require({'hash','status','exit'} <= set(reader.fieldnames or []), f'Invalid trace: {phase}')
        rows = list(reader)
    if not rows:
        return 'empty'
    if any(r['status'] != 'COMPLETED' or r['exit'] != '0' for r in rows):
        return 'not_all_completed'
    return 'completed'


def audit(run, *, finalizing=False):
    """Read-only audit. Finalizing is internal to the locked live controller."""
    ids, protected = snapshot(run)
    exit_path = run/'controller.exit'
    code = None
    if sr.exists(exit_path):
        value = sc.path_in(run, 'controller.exit').read_text().strip()
        require(re.fullmatch(r'[0-9]+', value) is not None, 'Invalid controller exit record')
        code = int(value)
    if finalizing:
        sc.path_in(run, 'controller.started')
        require(code is None and not sr.exists(exit_path), 'Controller exit already recorded')
    final = run/ca.FINAL
    marker = final/ca.READY
    if sr.exists(final):
        sc.path_in(run, ca.FINAL, directory=True)
    manifest = ca.verify_final(run) if sr.exists(marker) else None
    states, certs = sample_states(run, ids, protected, manifest)
    if manifest is not None:
        require(manifest['sample_order'] == ids and all(v == 'certified' for v in states.values()), 'Final cohort sample mismatch')
        state = ('cohort_verified_finalizing' if finalizing else
                 'cohort_verified' if code == 0 else 'cohort_verified_exit_unconfirmed')
    elif all(v == 'certified' for v in states.values()):
        state = 'samples_certified_only'
    else:
        state = 'incomplete'
    # A successful controller and fully verified cohort are prerequisites for
    # even considering deletion. No historical run is upgraded in place.
    review = state in ('cohort_verified', 'cohort_verified_finalizing')
    groups = []
    mounts = mount_points()
    for relative in GROUPS:
        p = run/relative
        if not sr.exists(p):
            continue
        sc.path_in(run, relative, directory=True)
        imp.protect([p], protected)
        info = tree_size(run, relative, mounts)
        phase = relative.split('/')[0]
        trace = trace_state(run, phase) if phase in PHASES else None
        reason = ('retain_incomplete_run' if not review else
                  'retain_unexpected_staging' if relative == ca.STAGE else
                  'retain_unverified_trace' if trace not in (None,'completed') else
                  'retain_unsafe_entries' if info['blocked'] or info['hardlinked_entries'] else
                  'review_candidate_only')
        groups.append({'path': relative, 'classification': reason, 'trace': trace, **info})
    return {'schema_version':1, 'run':str(run), 'state':state, 'controller_exit':code,
            'sample_order':ids, 'sample_states':states,
            'certified_samples':[s for s in ids if states[s]=='certified'],
            'uncertified_samples':[s for s in ids if states[s]!='certified'],
            'recovery':'none_needed' if review else 'new_run_after_confirming_old_jobs_stopped',
            'deletion_authorized':False, 'groups':groups,
            'certified_sample_file_logical_bytes':sum(f['size_bytes'] for m in certs.values() for f in m['files'].values()),
            'certified_cohort_file_logical_bytes':sum(f['size_bytes'] for f in manifest['files'].values()) if manifest is not None else None,
            'review_candidate_logical_bytes':sum(g['logical_bytes'] for g in groups if g['classification']=='review_candidate_only'),
            'review_candidate_allocated_bytes_estimate':sum(g['allocated_bytes_estimate'] for g in groups if g['classification']=='review_candidate_only'),
            'notes':['Read-only audit; no scheduler check, deletion, or resume performed.',
                     'Symlinks are counted without following targets; hardlinked bytes are excluded.',
                     'Allocated bytes are estimates, not a quota or guaranteed reclaimed space.',
                     'Task work may contain debugging evidence; a candidate is not approval to delete.',
                     'Runtime, acquisition/construction, unknown directories and permanent results are excluded.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True)
    args = parser.parse_args()
    try:
        run = lp.safe_path(args.run, 'Run')
        with imp.lock(run, False):
            result = audit(run)
        print(json.dumps(result, indent=2, sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, lp.PreflightError, db.DatabaseError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
