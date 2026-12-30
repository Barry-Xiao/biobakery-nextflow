#!/usr/bin/env python3
"""Full-depth sample execution orchestration (compute node).

Controller owns the exclusive run lock and calls this after the live mount
probe. Original raw reads are read only. No recovery, deletion or overwrite.
"""
import argparse
import csv
import os
from pathlib import Path
import re
import sys

import analysis_run as ar
import database_manager as db
import launcher_preflight as lp
import profile_handoff as handoff
import sample_completion as sc
import sample_identity as si
import sample_import as imp

PLAN = 'execution-plan.json'
PENDING = 'pending-samplesheet.csv'
STAGED = 'pending-profiling-results'
SUMMARY = 'sample-execution-status.json'
require = si.require


def startup(run, here):
    """Read-only checks before opening the controller lock or writing state."""
    db.directory(run)
    identity = ar.verify(run, here)
    require(identity['mode'] in ar.EXECUTABLE_ANALYSIS, 'Only executable analysis snapshots may execute here')
    for name in (*ar.identity_snapshot_files(identity), 'run-identity.json', imp.LOCK):
        sc.path_in(run, name)
    if 'project' in identity:
        import project_runtime as pr
        pr.verify_context(run,here,identity)
    roots = imp.managed(run)
    raw = sc.json_file(run, 'input-paths.json')
    reads, current = ar.input_paths(run/'samplesheet.csv', raw['reads_root'], full_depth=True)
    require([str(p) for p in reads] == raw['reads'] and current <= roots, 'Raw input paths changed before execution')
    imp.protect([run], roots | current)
    sc.path_in(run, 'provenance', directory=True)
    require(not any((run/'provenance').iterdir()), 'Nonempty startup provenance; recovery is not enabled')
    allowed = set(ar.identity_snapshot_files(identity)) | {'run-identity.json', imp.LOCK, 'provenance'}
    for p in run.iterdir():
        if p.name in allowed:
            continue
        require(re.fullmatch(r'controller-[0-9]+\.(out|err)', p.name) is not None,
                f'Unexpected existing run file: {p}; recovery is not enabled')
        db.regular(p)
    return identity


def site_paths(run, here, env):
    """Check effective writable paths before reference initialization or tasks."""
    identity = ar.verify(run, here)
    require(identity['mode'] in ar.EXECUTABLE_ANALYSIS, 'Executable analysis required')
    if 'project' in identity:
        import project_runtime as pr
        pr.verify_context(run,here,identity,env)
    raw = sc.json_file(run, 'input-paths.json')
    _, reads, roots = ar.validate_paths(env, here, run/'samplesheet.csv', str(run.parent), raw['reads_root'], True)
    require(list(map(str,reads))==raw['reads'] and sorted(map(str,roots))==raw['roots'], 'Raw paths changed while queued')
    imp.protect([run,Path(env['RUN_ROOT']),Path(env['DB_ROOT'])], roots)


def live(run, here, env):
    """Recheck both images, sealed references and immutable original sheet."""
    site_paths(run, here, env)
    ar.check_qc_image(run, here, env)
    ready = sc.json_file(run, 'ready-status.json')
    current = ar.inspect_run_site(run, here, env)
    require(current['action'] == 'reuse' and current['reference'] == ready['reference'] and
            current['profile_sif_sha256'] == ready['profile_sif_sha256'],
            'Reference or profiling image changed during execution')


def options(run):
    obj = sc.json_file(run, ar.EXECUTION_OPTIONS)
    si.keys(obj, ('source_runs',), 'Execution options')
    sources = obj['source_runs']
    require(sources is None or isinstance(sources, list), 'Invalid source list')
    if sources is not None:
        require(all(isinstance(p, str) for p in sources), 'Invalid source path')
        return [str(lp.safe_path(p, 'Previous run')) for p in sources]
    return None


def rows(run):
    with sc.path_in(run, 'samplesheet.csv').open(newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        require(reader.fieldnames == list(si.FIELDS), 'Invalid original sheet')
        return list(reader)


def exclusive_json(run, name, obj):
    target = imp.destination(run, name, protected=imp.managed(run))
    with target.open('xb') as f:
        f.write(db.canonical(obj)); f.flush(); os.fsync(f.fileno())
    db.sync_dir(target.parent)


def prepare(run, here, env, lock_fd):
    live(run, here, env)
    require(ar.verify(run, here)['mode'] in ar.EXECUTABLE_ANALYSIS, 'Executable analysis required')
    mount = sc.json_file(run, 'mount-probe/reports/mount-probe.json')
    require(mount['status'] == 'passed' and mount['work_writable'] is True, 'Mount probe not passed')
    require(not os.path.lexists(run/PLAN) and not os.path.lexists(run/PENDING), 'Execution already planned; no recovery yet')
    roots = imp.managed(run)
    raw = sc.json_file(run, 'input-paths.json')['reads_root']
    inputs = si.collect_inputs(run/'samplesheet.csv', raw)
    snapshot = si.processing_from_snapshot(run, here)
    plan = imp.plan_for_run(inputs, snapshot['processing'], env['RUN_ROOT'], run, raw, options(run))
    pending = [r for r in rows(run) if r['sample'] in plan['pending']]
    require(len(pending) == len(plan['pending']), 'Pending inventory mismatch')
    with imp.destination(run, PENDING, protected=roots).open('x', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=si.FIELDS); writer.writeheader(); writer.writerows(pending)
        f.flush(); os.fsync(f.fileno())
    data = {'schema_version': 1, 'run_identity_sha256': db.hash_file(run/'run-identity.json'), 'snapshot': snapshot, 'inputs': inputs,
            'reuse_plan': plan, 'pending_sheet_sha256': db.hash_file(run/PENDING)}
    exclusive_json(run, PLAN, {**data, 'execution_sha256': si.digest(data)})
    imported = imp.import_plan(plan, inputs, snapshot, here, raw, target_lock_fd=lock_fd)
    require(set(imported) == set(plan['reused']), 'Import inventory mismatch')
    return len(pending)


def load(run, here):
    data = sc.json_file(run, PLAN)
    si.keys(data, ('schema_version','run_identity_sha256','snapshot','inputs','reuse_plan','pending_sheet_sha256','execution_sha256'), 'Execution plan')
    require(data['schema_version'] == 1 and data['execution_sha256'] == si.digest({k:v for k,v in data.items() if k!='execution_sha256'}), 'Execution plan checksum mismatch')
    require(db.hash_file(sc.path_in(run, 'run-identity.json')) == data['run_identity_sha256'], 'Run identity changed')
    require(si.processing_from_snapshot(run, here) == data['snapshot'] and data['snapshot']['source_mode'] in ar.EXECUTABLE_ANALYSIS, 'Processing snapshot changed')
    raw = sc.json_file(run, 'input-paths.json')['reads_root']
    roots = imp.current_roots(run, data['inputs'], raw)
    plan = data['reuse_plan']
    require(plan['plan_sha256'] == si.digest({k:v for k,v in plan.items() if k!='plan_sha256'}) and plan['target_run'] == str(run), 'Reuse plan changed')
    require(len(plan['pending']) + len(plan['reused']) == len(data['inputs']) and
            not set(plan['pending']) & set(plan['reused']) and set(plan['pending']) | set(plan['reused']) == set(data['inputs']), 'Invalid sample partition')
    path = sc.path_in(run, PENDING)
    require(db.hash_file(path) == data['pending_sheet_sha256'], 'Pending sheet changed')
    pending = [r for r in rows(run) if r['sample'] in plan['pending']]
    with path.open(newline='') as f:
        reader = csv.DictReader(f)
        require(reader.fieldnames == list(si.FIELDS) and list(reader) == pending, 'Pending sheet does not match execution plan')
    for sample in plan['reused']:
        # No dependency on the old run after import, including historical roots.
        manifest = sc.json_file(run, Path(sc.ROOT)/sample/sc.MANIFEST)
        roots |= imp.historical_roots(run, sample, manifest)
        require(si.compatible(manifest['input'], data['inputs'][sample], manifest['processing'], data['snapshot']['processing']), 'Imported sample incompatible')
        marker = sc.json_file(run, Path(sc.ROOT)/sample/sc.READY)
        require(marker['manifest_sha256'] == plan['samples'][sample]['selected']['manifest_sha256'] == db.hash_file(run/sc.ROOT/sample/sc.MANIFEST), 'Imported certificate changed')
    imp.protect([run], roots)
    return data, pending, roots


def handoff_pending(run, here, env):
    live(run, here, env)
    _, pending, _ = load(run, here)
    require(pending, 'No pending samples to hand off')
    handoff.sheet(run, pending_rows=pending)


def certify(run, here, env):
    live(run, here, env)
    data, pending, roots = load(run, here)
    require(pending, 'No pending samples to certify')
    # Upstream merges are necessarily pending-only. Keep them (and SAMs) in
    # isolated staging, and publish only exact native per-sample files.
    for row in pending:
        s = row['sample']
        files = [*sc.tax_paths(s).values(), *sc.native_paths(s).values()]
        for relative in files:
            src = sc.path_in(run, Path(STAGED)/relative.relative_to('results'))
            expected = sc.file_record(src)
            imp.copy_exact(src, imp.destination(run, relative, True, roots), expected)
        sc.publish(run, data['inputs'][s], data['snapshot'], here)
        print('SAMPLE_EXECUTION_TEST_CERTIFIED', s, flush=True)


def finish(run, here, env):
    live(run, here, env)
    data, pending, _ = load(run, here)
    plan = data['reuse_plan']
    ordered = [r['sample'] for r in rows(run)]
    certs = {}
    for s in ordered:
        m = sc.verify(run, s)
        require(si.compatible(m['input'], data['inputs'][s], m['processing'], data['snapshot']['processing']), 'Completed sample incompatible')
        # Reused raw inputs were checked during import; rehash after any new
        # tasks. Newly processed inputs were rehashed during certification.
        if s in plan['reused']:
            si.verify_unchanged(data['inputs'][s])
        si.check_metadata(data['inputs'][s])
        certs[s] = db.hash_file(run/sc.ROOT/s/sc.MANIFEST)
    require({p.name for p in sc.path_in(run, sc.ROOT, directory=True).iterdir()} == set(ordered), 'Unexpected sample certificates')
    exclusive_json(run, SUMMARY, {'schema_version':1, 'status':'samples_certified',
        'cohort_aggregation':'not_run', 'sample_order':ordered, 'reused':plan['reused'],
        'processed':[r['sample'] for r in pending], 'certificates':certs,
        'execution_sha256':data['execution_sha256']})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('startup','site-check','prepare','handoff','certify','finish','check'))
    parser.add_argument('--run',required=True); parser.add_argument('--alpine-dir',required=True)
    args = parser.parse_args()
    try:
        run = lp.safe_path(args.run, 'Run'); here = lp.safe_path(args.alpine_dir, 'Alpine directory')
        if args.action == 'startup':
            startup(run, here)
        else:
            # Descriptor 9 is held by the controller, not independently acquired
            # and released here. Reject execution outside that lock contract.
            with imp.lock(run, True, inherited_fd=9):
                if args.action == 'site-check': site_paths(run, here, os.environ)
                elif args.action == 'prepare': print(prepare(run, here, os.environ, 9))
                elif args.action == 'handoff': handoff_pending(run, here, os.environ)
                elif args.action == 'certify': certify(run, here, os.environ)
                elif args.action == 'finish': finish(run, here, os.environ)
                else: live(run, here, os.environ); load(run, here)
    except (OSError, ValueError, KeyError, TypeError, lp.PreflightError, db.DatabaseError) as e:
        print(f'ERROR: {e}',file=sys.stderr); return 2
    return 0


if __name__ == '__main__':
    os.umask(0o077)
    sys.exit(main())
