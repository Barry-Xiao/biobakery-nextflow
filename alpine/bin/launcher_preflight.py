#!/usr/bin/env python3
"""006C-1: inspect site and reference readiness without preparing references."""
import argparse
import csv
import json
import os
from pathlib import Path
import re
import sys

import check_sheet
import database_manager as db


# CURC Alpine Hardware / Quality of Service, checked 2026-12-29:
# https://curc.readthedocs.io/en/latest/clusters/alpine/alpine-hardware.html
# CU Anschutz campus-wide limit: 200 jobs across QoS/partitions. Apply the
# same conservative per-controller ceiling to all supported CPU deployments;
# this is not a live account quota or a reservation of shared capacity.
ALPINE_JOB_BUDGET = 200
CONTROLLER_JOB_SLOTS = 1
MAX_CHILD_JOBS = ALPINE_JOB_BUDGET - CONTROLLER_JOB_SLOTS


class PreflightError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise PreflightError(message)


def safe_path(value, label):
    require(bool(re.fullmatch(r'/[A-Za-z0-9_./-]+', value)) and
            value != '/' and not value.startswith('//') and os.path.normpath(value) == value,
            f'{label} must be a normalized absolute @-free path: {value}')
    return Path(value)


def writable_parent(path, label, writable=True):
    """Check nearest existing ancestor without creating directories."""
    p = path
    while not os.path.lexists(p):
        p = p.parent
    require(p.is_dir() and os.access(p, os.R_OK | os.X_OK | (os.W_OK if writable else 0)),
            f'{label} has no accessible {"writable " if writable else ""}directory at {p}')


def overlaps(a, b):
    # Canonicalization is only for overlap detection, never for executable paths.
    a, b = a.resolve(), b.resolve()
    return a == b or a in b.parents or b in a.parents


def image_identity(path):
    require(path.is_file() and path.stat().st_size > 0, f'Missing/empty profiling SIF: {path}')
    sidecar = Path(str(path) + '.sha256')
    require(sidecar.is_file(), f'Missing SIF checksum sidecar: {sidecar}')
    fields = sidecar.read_text(encoding='utf-8').split()
    require(bool(fields) and db.HEX.fullmatch(fields[0]), f'Invalid SIF checksum sidecar: {sidecar}')
    # Use configured path, not the potentially stale filename in the sidecar.
    require(db.hash_file(path) == fields[0], f'Profiling SIF SHA256 mismatch: {path}')
    return fields[0]


def reference_plan(manager):
    """Only the manager interprets on-disk state; errors must propagate."""
    status = manager.status()
    state = status['state']
    if state == 'ready':
        action = 'reuse'
    elif state in ('missing', 'preparing', 'finalization_pending'):
        require(status['build_enabled'], 'Reference preparation disabled by lock; stop and inspect')
        action = 'prepare' if state == 'missing' else 'resume_preparation'
    else:
        raise PreflightError(f'Unknown reference state: {state}; stop and inspect')
    return {'action': action, 'reference': status}


def inspect_site(env, here, sheet, *, project=False, image_validator=None):
    require(project == (image_validator is not None),
            'Project preflight requires its release-aware image validator')
    def setting(key):
        value = env.get(key, '')
        require(bool(value) and 'CHANGE_ME' not in value, f'Configure {key} in ' + ('project configuration' if project else 'alpine/site.env'))
        return value

    require(sys.version_info >= (3, 9), 'Host Python >=3.9 required')
    here = safe_path(str(here), 'Repository path')
    root = safe_path(setting('DB_ROOT'), 'DB_ROOT')
    runs = safe_path(setting('RUN_ROOT'), 'RUN_ROOT')
    image = safe_path(setting('PROFILE_SIF'), 'PROFILE_SIF')
    sheet = safe_path(str(Path(sheet)), 'Sample sheet')
    version = env.get('DB_VERSION', 'v1')
    require(version == 'v1', 'Only reference v1 is supported')
    require(env.get('NEXTFLOW_MODULE') == 'nextflow/25.10.2' and env.get('NXF_VER') == '25.10.2',
            'Use the tested NEXTFLOW_MODULE=nextflow/25.10.2 and NXF_VER=25.10.2')
    nxf = setting('NEXTFLOW_BIN')
    if '/' in nxf:
        safe_path(nxf, 'NEXTFLOW_BIN')
    else:
        require(bool(re.fullmatch(r'[A-Za-z0-9_.-]+', nxf)), 'Invalid NEXTFLOW_BIN')
    for key in ('SLURM_ACCOUNT', 'SLURM_PARTITION', 'SLURM_QOS', 'SLURM_LONG_QOS'):
        require(bool(re.fullmatch(r'[A-Za-z0-9_.-]+', setting(key))), f'Invalid {key}')
    require(env['SLURM_PARTITION'] == 'acpu' and env['SLURM_QOS'] == 'cpu-normal' and
            env['SLURM_LONG_QOS'] == 'cpu-long', '006C-1 supports Alpine acpu/cpu-normal/cpu-long')
    for key in ('QUEUE_SIZE', 'CONTROLLER_CPUS'):
        require(bool(re.fullmatch(r'[1-9][0-9]*', setting(key))), f'{key} must be a positive integer')
    require(int(env['QUEUE_SIZE']) <= MAX_CHILD_JOBS,
            f'QUEUE_SIZE must be <= {MAX_CHILD_JOBS} (Alpine pipeline job ceiling; one controller slot reserved)')
    # Analysis controller resources are not changed/approved by this preflight.
    setting('CONTROLLER_MEM'); setting('CONTROLLER_TIME')
    if not project:
        for value in setting('BIND_ROOTS').split(','):
            bind = safe_path(value, 'BIND_ROOTS entry')
            require(bind.is_dir() and os.access(bind, os.R_OK | os.X_OK), f'Inaccessible bind root: {bind}')
    require(not overlaps(root, runs) and not overlaps(root, here.parent) and
            not overlaps(root, image) and not overlaps(root, sheet),
            'DB_ROOT must be separate from RUN_ROOT, repository, SIF and sample sheet')
    require(not overlaps(runs, here.parent) and not overlaps(runs, image),
            'RUN_ROOT must be separate from repository and SIF')
    writable_parent(runs, 'RUN_ROOT')
    count = check_sheet.validate(sheet)
    # Even preflight's private temporary directories must not be created in
    # the input tree. Protect both logical and resolved read parents.
    with sheet.open(newline='', encoding='utf-8-sig') as f:
        for row in csv.DictReader(f):
            for key in ('read_1', 'read_2'):
                if row.get(key):
                    read = Path(row[key])
                    for parent in (read.parent, read.resolve().parent):
                        require(not overlaps(parent, runs) and not overlaps(parent, root),
                                f'RUN_ROOT/DB_ROOT overlaps raw input directory: {parent}')
    manager = db.Manager(root, version, lock_dir=here/'conf/references') if project else db.Manager(root, version)
    plan = reference_plan(manager)
    # A ready release can live on read-only shared storage; preparation cannot.
    writable_parent(root, 'DB_ROOT', writable=plan['action'] != 'reuse')
    identity = (image_validator(image) if project else
                {'profile_sif': str(image), 'profile_sif_sha256': image_identity(image)})
    return plan | identity | {'mode': 'preflight_only', 'sample_count': count,
                              'samplesheet': str(sheet), 'run_root': str(runs)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--alpine-dir', required=True)
    parser.add_argument('--input', required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(inspect_site(os.environ, args.alpine_dir, args.input), sort_keys=True, indent=2))
    except db.BusyError as exc:
        print(f'BUSY: {exc}', file=sys.stderr)
        return 4
    except (PreflightError, db.DatabaseError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
