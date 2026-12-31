#!/usr/bin/env python3
"""Project-oriented public interface. Delegate scientific and submission work."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import analysis_run as ar
import container_release as cr
import database_manager as db
import generate_samplesheet as gs
import launcher_preflight as lp
import project_config as pc
import project_init as pi
import select_pilot_samples as pilot


def project_root(explicit):
    if explicit is not None:
        return pi.project_path(explicit)
    cwd = pi.project_path('.')
    for path in (cwd, *cwd.parents):
        if os.path.lexists(path/'project.json'):
            return path  # an invalid nearest marker must fail, not fall back
    raise ValueError('No project found; cd into an initialized project or use --project PATH')


def filename(name, suffix='.csv'):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*'+re.escape(suffix), name):
        raise ValueError(f'Use a {suffix} filename within project/samplesheets, not a path: {name}')
    return name


def sheet(cfg, name):
    path = cfg.samplesheets/filename(name)
    db.regular(path)
    return path


def samples(cfg, args):
    output = cfg.samplesheets/filename(args.output)
    gs.validate_output_location(cfg.raw_root, output)
    matcher = re.compile(args.pair_regex)
    pc.require({'sample', 'mate'}.issubset(matcher.groupindex),
               '--pair-regex must define named groups sample and mate')
    reads = gs.discover(cfg.raw_root, args.recursive)
    for path in reads:
        lp.safe_path(str(path), 'FASTQ path')
        pc.require(pilot.contains(cfg.raw_root, path), f'FASTQ resolves outside READS_ROOT: {path}')
    rows = gs.build_rows(reads, cfg.settings['READ_TYPE'], matcher)
    gs.validate_output_location(cfg.raw_root, output)
    gs.write_sheet(output, rows)
    print(f'SAMPLESHEET_GENERATED: {len(rows)} samples, {len(reads)} FASTQs\nOutput: {output}')
    return 0


def select(cfg, args):
    path = sheet(cfg, args.input)
    output = cfg.samplesheets/filename(args.output)
    command = ['--input', str(path), '--output', str(output), '--reads-root', str(cfg.raw_root),
               '--n-samples', str(args.count), '--strategy', args.strategy, '--seed', str(args.seed),
               '--metric', args.metric]
    if args.depth_csv:
        depth = cfg.samplesheets/filename(args.depth_csv)
        db.regular(depth)
        command += ['--depth-csv', str(depth)]
    return pilot.main(command)


def check(cfg, args):
    plan = cfg.reference_plan()
    images = cfg.verify_images()
    inputs = None
    if args.input:
        path = sheet(cfg, args.input)
        rows, sizes = pilot.inventory(path, cfg.raw_root)
        inputs = {'sheet': str(path), 'samples': len(rows), 'compressed_bytes': sum(sizes.values())}
    print(json.dumps({'project': str(cfg.root), 'reference': plan, 'image_sha256': images,
                      'inputs': inputs, 'status': 'configuration_passed'}, indent=2, sort_keys=True))
    print('PROJECT_CHECK_PASSED (configuration and approved container identities; no jobs submitted)')
    print('Host modules, Slurm and biological execution are not tested by check; run --plan-only checks the host.')
    return 0


def marker(run, relative):
    """Only check independent regular files under real directories."""
    path = run
    parts = Path(relative).parts
    for name in parts[:-1]:
        path = path/name
        if not os.path.lexists(path):
            return None
        db.directory(path)
    path = path/parts[-1]
    if not os.path.lexists(path):
        return None
    db.regular(path)
    return path


def run_status(run, root):
    db.directory(run)
    identity_path = marker(run, 'run-identity.json')
    if identity_path is None:
        return {'run': run.name, 'state': 'incomplete_snapshot'}
    identity = db.read_json(identity_path)[0]
    pc.require(identity.get('project') == str(root), 'Run identity does not belong to this project')
    mode = identity.get('mode')
    pc.require(mode in ar.FULL_DEPTH, 'Unrecognized project run mode')
    if mode == 'analysis_plan':
        return {'run': run.name, 'mode': mode, 'state': 'plan_only'}
    exit_path = marker(run, 'controller.exit')
    exit_code = None
    if exit_path:
        exit_code = int(exit_path.read_text().strip())
    cohort = marker(run, 'results/cohort/COHORT_COMPLETE') is not None
    cleanup = marker(run, 'cleanup-complete.json') is not None
    if exit_code is not None:
        if exit_code != 0:
            state = 'failed'
        elif cohort and cleanup:
            state = 'complete_recorded'
        else:
            state = 'inconsistent_exit'
    elif marker(run, 'cleanup-started.json'):
        state = 'cleanup_started_no_exit'
    elif cohort:
        state = 'cohort_certified_no_exit'
    elif marker(run, 'sample-execution-status.json'):
        state = 'samples_certified_no_exit'
    elif marker(run, 'controller.started'):
        state = 'controller_started_no_exit'
    else:
        state = 'not_started_or_queued'
    jobs = sorted({m.group(1) for p in run.iterdir()
                   if (m := re.fullmatch(r'controller-([0-9]+)\.(?:out|err)', p.name))})
    return {'run': run.name, 'mode': mode, 'state': state, 'controller_exit': exit_code,
            'controller_job_ids_from_logs': jobs, 'cohort_marker': cohort, 'cleanup_receipt': cleanup}


def status(root, alpine, args):
    root, _ = pc.project_structure(root, alpine)
    parent = root/'runs/analysis'
    entries = []
    if os.path.lexists(parent):
        db.directory(parent)
        if args.run:
            pc.require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', args.run), 'Specify a run directory name, not a path')
            paths = [parent/args.run]
        else:
            paths = sorted(parent.iterdir(), key=lambda p: p.name)
        for path in paths:
            if not path.is_dir() or path.is_symlink():
                pc.require(not args.run, f'Not a managed run directory: {path}')
                continue
            entries.append(run_status(path, root))
    elif args.run:
        raise ValueError('No analysis runs found')
    print(json.dumps({'project': str(root), 'runs': entries}, indent=2))
    print('Status reflects saved files, not live Slurm state or a full integrity audit.')
    return 0


def revision(alpine):
    return subprocess.check_output(['git', '-C', str(alpine.parent), 'rev-parse', 'HEAD'], text=True).strip()


def parser():
    p = argparse.ArgumentParser(prog='biobakery-alpine', description=__doc__, allow_abbrev=False)
    def scope(q):
        q.add_argument('--project', metavar='PATH', default=argparse.SUPPRESS,
                       help='Project directory (otherwise discover from current directory)')
    scope(p)
    p.add_argument('--version', action='store_true', help='Show workflow Git revision')
    sub = p.add_subparsers(dest='command')
    def command(name, help, parent=sub, scoped=True):
        q = parent.add_parser(name, help=help, description=help, allow_abbrev=False)
        if scoped:
            scope(q)
        return q
    q = command('init', 'Initialize a new or empty project', scoped=False)
    q.add_argument('destination')
    q = command('samples', 'Generate a sample sheet from configured FASTQs')
    q.add_argument('--output', default='full_cohort.csv')
    q.add_argument('--recursive', action='store_true')
    q.add_argument('--pair-regex', default=gs.PAIR)
    q = command('pilot', 'Select representative full-depth benchmark samples')
    q.add_argument('--input', default='full_cohort.csv')
    q.add_argument('--output', default='benchmark.csv')
    q.add_argument('--count', type=int, default=5)
    q.add_argument('--strategy', choices=['depth', 'random', 'largest', 'smallest'], default='depth')
    q.add_argument('--seed', type=int, default=42)
    q.add_argument('--depth-csv', help='Optional depth CSV filename in samplesheets/')
    q.add_argument('--metric', choices=['raw_reads', 'raw_bases'], default='raw_reads')
    q = command('check', 'Read-only configuration, database and container release checks')
    q.add_argument('--input', help='Also validate a project sample sheet')
    q = command('db', 'Reference database operations (analysis prepares missing databases automatically)')
    d = q.add_subparsers(dest='db_command', required=True)
    q = command('status', 'Inspect the managed reference release', parent=d)
    q.add_argument('--full', action='store_true', help='Hash all reference files; run on a compute node')
    command('prepare', 'Submit reference-only preparation if needed', parent=d)
    q = command('container', 'Software container operations')
    d = q.add_subparsers(dest='container_command', required=True)
    for name, help_text in [('status', 'Check selected installed images against release identities'),
                            ('prepare', 'Submit independent builds for missing selected images')]:
        q = command(name, help_text, parent=d)
        q.add_argument('--kind', choices=['preprocessing','profiling'], help='Select one kind (default: both)')
    q = command('run', 'Submit full-depth biological analysis through the existing controller')
    q.add_argument('--input', required=True, help='CSV filename in samplesheets/')
    q.add_argument('--name', dest='run_name', help='Run label')
    q.add_argument('--plan-only', action='store_true', help='Validate effective host configuration without submitting jobs')
    q.add_argument('--no-reuse', action='store_true', help='Disable automatic sample reuse for this run')
    q = command('status', 'Show recorded project run progress (no scheduler queries)')
    q.add_argument('--run', help='Show only this exact run directory name')
    return p


def main(argv=None, alpine=pi.ALPINE):
    p = parser()
    args = p.parse_args(argv)
    try:
        if args.version:
            pc.require(args.command is None, '--version is a standalone option')
            print('biobakery-alpine workflow revision: '+revision(alpine))
            return 0
        if not args.command:
            p.print_help()
            return 0
        explicit = getattr(args, 'project', None)
        if args.command == 'init':
            pc.require(explicit is None, 'init takes a destination, not --project')
            print('Project initialized: '+str(pi.initialize(args.destination, alpine)))
            print('Edit config/site.env; see config/CONFIGURATION.md.')
            return 0
        root = project_root(explicit)
        if args.command == 'status':
            return status(root, alpine, args)
        if args.command == 'run':
            filename(args.input)
            command = ['bash', str(alpine/'project_run.sh'), '--project', str(root), '--input', args.input]
            if args.run_name is not None:
                command += ['--run-name', args.run_name]
            if args.plan_only:
                command += ['--plan-only']
            if args.no_reuse:
                command += ['--no-reuse']
            return subprocess.run(command).returncode
        if args.command == 'db' and args.db_command == 'prepare':
            return subprocess.run(['bash', str(alpine/'project_db.sh'), str(root)]).returncode
        operation = {'check': 'analysis', 'db': 'db-status', 'container': 'container-status'}.get(args.command, args.command)
        prefixes = None
        if args.command == 'container':
            prefixes = tuple(k for k,v in cr.KINDS.items() if args.kind is None or v == args.kind)
            if args.container_command == 'prepare':
                return subprocess.run(['bash', str(alpine/'project_container.sh'), str(root), *prefixes]).returncode
        cfg = pc.load_project(root, operation, alpine, prefixes=prefixes)
        if args.command == 'samples':
            return samples(cfg, args)
        if args.command == 'pilot':
            return select(cfg, args)
        if args.command == 'check':
            return check(cfg, args)
        if args.command == 'db':
            print(json.dumps(cfg.reference_status(full=args.full), indent=2, sort_keys=True))
            return 0
        if args.command == 'container':
            rows = cr.status(cfg.alpine, cfg.settings, cfg.images, prefixes)
            print(json.dumps({'containers': rows, 'validation': 'approved_image_sha256'}, indent=2))
            return 0 if all(row['state'] == 'ready' for row in rows) else 2
        raise ValueError('Unsupported command')
    except db.BusyError as exc:
        print(f'BUSY: {exc}', file=sys.stderr)
        return 4
    except (lp.PreflightError, db.DatabaseError, OSError, ValueError, RuntimeError,
            KeyError, TypeError, subprocess.CalledProcessError, re.error) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    os.umask(0o077)
    sys.exit(main(alpine=Path(__file__).absolute().parents[1]))
