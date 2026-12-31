#!/usr/bin/env python3
"""Project-to-engine adapter; never consult live project settings after capture.

The old engine's settings.env format is retained for historical reuse/cleanup.
QUEUE_SIZE is derived for the common Nextflow config; phase configs override it.
BIND_ROOTS is an unused legacy slot, not a source of container mounts.
"""
import os
from pathlib import Path
import shlex

import analysis_resources as resources
import container_release as cr
import analysis_run as ar
import database_manager as db
import launcher_preflight as lp
import project_config as pc


def resource_values(content):
    return resources.validate(pc.unique_json(content))


def runtime_settings(values, root, resource_bytes):
    data = resource_values(resource_bytes)
    derived = {'RUN_ROOT': str(root/'runs'),
               'QUEUE_SIZE': str(data['analysis']['queue_size']), 'BIND_ROOTS': ''}
    return {key: derived[key] if key in derived else values[key] for key in ar.SETTINGS}


def validate_paths(values, root, here, parent):
    """Recheck write-boundary paths without reopening any mutable config files."""
    root = lp.safe_path(str(root), 'Project')
    here = Path(here)
    pc.separate(root, here.parent, 'Project')
    for path in (root, root/'runs'):
        pc.directory(path, writable=path != root)
    ar.need(parent == root/'runs/analysis', 'Project run parent must be project/runs/analysis')
    if os.path.lexists(parent):
        pc.directory(parent, writable=True)
    raw = pc.read_root(values, root, here.parent)
    reference = pc.database_root(values, root, here.parent, raw)
    pc.image_paths(values, root, here.parent, raw, reference)
    pc.scheduler(values)
    return raw


def inspect_site(values, env, here, sheet):
    policy = pc.choice(values, 'DB_POLICY', ('auto', 'reuse-only'))
    plan = lp.inspect_site(env, here, sheet, project=True,
                           image_validator=lambda image: cr.verify(here, values, 'PROFILE', image))
    ar.need(policy != 'reuse-only' or plan['action'] == 'reuse',
            'DB_POLICY=reuse-only requires a ready compatible database; no preparation allowed')
    return plan


def verify_context(run, here, identity, env=None):
    """Use immutable run copies, even if live project config changed or vanished."""
    root = lp.safe_path(identity['project'], 'Recorded project')
    db.directory(run)
    values = pc.parse_site((run/ar.PROJECT_SITE).read_bytes())
    raw = validate_paths(values, root, here, run.parent)
    expected = runtime_settings(values, root, (run/'resources.json').read_bytes())
    settings = ''.join(f'export {key}={shlex.quote(value)}\n' for key,value in expected.items())
    ar.need((run/'settings.env').read_text() == settings, 'Project runtime settings mismatch')
    if env is not None:
        ar.need(all(env.get(k) == v for k,v in expected.items()), 'Effective project runtime settings changed')
    paths = db.read_json(run/'input-paths.json')[0]
    ar.need(paths['reads_root'] == str(raw), 'Project raw root differs from captured input paths')
    _, reads, roots = ar.validate_paths(expected, here, run/'samplesheet.csv',
                                        str(run.parent), str(raw), True)
    ar.need(list(map(str,reads)) == paths['reads'] and sorted(map(str,roots)) == paths['roots'],
            'Project input paths changed after submission')
    return values
