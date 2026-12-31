#!/usr/bin/env python3
"""Reference-only project submission and immutable controller preflight."""
import argparse
import os
from pathlib import Path
import shlex
import sys
import tempfile

import analysis_run as ar
import container_release as cr
import database_manager as db
import launcher_preflight as lp
import project_config as pc
import project_init as pi

SETTINGS = ('DB_ROOT', 'DB_VERSION', 'PROFILE_SIF', 'SLURM_ACCOUNT',
            'SLURM_PARTITION', 'SLURM_QOS', 'SLURM_LONG_QOS', 'CONTROLLER_CPUS',
            'CONTROLLER_MEM', 'CONTROLLER_TIME', 'NEXTFLOW_MODULE', 'NEXTFLOW_BIN', 'NXF_VER')


def inspect(values, root, alpine):
    """Use captured values only; do not reopen project configuration."""
    raw = pc.read_root(values, root, alpine.parent)
    ref = pc.database_root(values, root, alpine.parent, raw)
    images = pc.image_paths(values, root, alpine.parent, raw, ref, profiling_only=True)
    pc.scheduler(values)
    plan = lp.reference_plan(db.Manager(ref, values['DB_VERSION'], lock_dir=alpine/'conf/references'))
    pc.require(values['DB_POLICY'] != 'reuse-only' or plan['action'] == 'reuse',
               'DB_POLICY=reuse-only requires a ready compatible database; no preparation allowed')
    lp.writable_parent(ref, 'DB_ROOT', writable=plan['action'] != 'reuse')
    return plan | cr.verify(alpine, values, 'PROFILE', images[0])


def settings_text(values):
    return ''.join(f'export {key}={shlex.quote(values[key])}\n' for key in SETTINGS)


def put(path, data):
    with path.open('xb') as f:
        f.write(data)


def create(project, alpine=pi.ALPINE):
    cfg = pc.load_project(project, 'db-prepare', alpine)
    initial = inspect(cfg.settings, cfg.root, cfg.alpine)
    # Ready release: no job and no snapshot required. Do not touch DB bytes.
    if initial['action'] == 'reuse':
        return None
    revision = ar.git_commit(cfg.alpine.parent)
    parent = cfg.run_root/'infrastructure'
    parent.mkdir(exist_ok=True)
    pc.directory(parent, writable=True)
    run = Path(tempfile.mkdtemp(prefix='db-', dir=parent))
    put(run/'project-site.env', cfg.site_bytes)
    put(run/'settings.env', settings_text(cfg.settings).encode())
    put(run/'initial-status.json', db.canonical(initial))
    record = {'schema_version': 1, 'kind': 'db_prepare', 'project': str(cfg.root),
              'revision': revision, 'run': str(run), 'files': {
                  name: db.hash_file(run/name) for name in
                  ('project-site.env', 'settings.env', 'initial-status.json')}}
    put(run/'snapshot.json', db.canonical(record))
    return run


def verify(run, alpine=pi.ALPINE):
    run = pc.safe_path(str(run), 'Infrastructure run')
    db.directory(run)
    record = db.read_json(run/'snapshot.json')[0]
    pc.require(record.get('schema_version') == 1 and record.get('kind') == 'db_prepare'
               and record.get('run') == str(run), 'Invalid reference preparation snapshot')
    root, alpine = pc.project_structure(record['project'], alpine, write_runs=True)
    pc.require(run.parent == root/'runs/infrastructure' and run.name.startswith('db-'),
               'Not a managed infrastructure run')
    db.directory(run.parent)
    pc.require(record['revision'] == ar.git_commit(alpine.parent), 'Workflow revision changed while queued')
    pc.require(set(record['files']) == {'project-site.env', 'settings.env', 'initial-status.json'},
               'Invalid snapshot file inventory')
    for name, digest in record['files'].items():
        db.regular(run/name)
        pc.require(db.hash_file(run/name) == digest, f'Changed snapshot file: {name}')
    values = pc.parse_site((run/'project-site.env').read_bytes())
    pc.require((run/'settings.env').read_text() == settings_text(values), 'Inconsistent saved settings')
    initial = db.read_json(run/'initial-status.json')[0]
    current = inspect(values, root, alpine)
    pc.require(cr.same_capture(initial, current, 'PROFILE') and
               initial['reference']['lock_sha256'] == current['reference']['lock_sha256'],
               'Profiling SIF or reference lock changed while queued')
    pc.require(initial['action'] in ('prepare', 'resume_preparation'), 'Invalid initial preparation action')
    return current


def main(alpine=pi.ALPINE):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    c = sub.add_parser('create'); c.add_argument('project')
    c = sub.add_parser('verify'); c.add_argument('run')
    a = p.parse_args()
    try:
        if a.command == 'create':
            run = create(a.project, alpine)
            print(run if run else 'READY')
        else:
            print(db.canonical(verify(a.run, alpine)).decode(), end='')
        return 0
    except db.BusyError as e:
        print(f'BUSY: {e}', file=sys.stderr); return 4
    except (db.DatabaseError, lp.PreflightError, OSError, ValueError, KeyError, RuntimeError) as e:
        print(f'ERROR: {e}', file=sys.stderr); return 2


if __name__ == '__main__':
    os.umask(0o077)
    sys.exit(main(Path(__file__).absolute().parents[1]))
