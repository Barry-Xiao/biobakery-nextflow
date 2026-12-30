#!/usr/bin/env python3
"""009C-4-2: explicit, reviewed cleanup of certified managed runs.

Manual cleanup requires stopped jobs. Automatic cleanup runs only in the
finalizing controller with its inherited lock and verified Slurm child jobs.
No in-place resume or cleanup of failed runs.
"""
import argparse
import csv
from collections import defaultdict
from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import shlex
import stat
import sys
import time
import json

import analysis_execution as ex
import cohort_aggregation as ca
import database_manager as db
import launcher_preflight as lp
import run_retention as rr
import sample_completion as sc
import sample_identity as si
import sample_import as imp
import sample_reuse as sr

require = si.require
START = 'cleanup-started.json'
DONE = 'cleanup-complete.json'
FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# Controller-side Nextflow reports, not publishDir copies of task files.
WORKFLOW_REPORTS = {f'{ex.STAGED}/{name}' for name in (
    'input_check/mgx_failed_samples.txt', 'input_check/mgx_input_check.tsv',
    'pipeline_info/software_versions.tsv')}
REPORT_DIRS = {f'{ex.STAGED}/input_check', f'{ex.STAGED}/pipeline_info'}
RETAINED_REPORTS = WORKFLOW_REPORTS | {f'{ex.STAGED}/pipeline_info/pipeline_log.txt'}


def signature(s):
    return [s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_nlink,
            s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_blocks]


@contextmanager
def directory(run, relative):
    """Open only real directories beneath the selected run, never links."""
    fd = os.open(run, FLAGS)
    try:
        for part in db.relative(str(relative)).parts:
            child = os.open(part, FLAGS, dir_fd=fd)
            os.close(fd); fd = child
        yield fd
    finally:
        os.close(fd)


def mount_check(path, s, device, mounts):
    require(s.st_dev == device and path not in mounts,
            f'Mounted or different-device entry: {path}')
    require(s.st_uid == os.geteuid(), f'Entry is not owned by current user: {path}')


def scan(run, rel, mounts):
    """Return a no-follow metadata inventory. Never read a symlink target."""
    base = run.resolve(); path = base/rel; device = run.stat().st_dev
    require(not any(p == path or (base in p.parents and p in path.parents) for p in mounts),
            f'Nested mount at cleanup root: {rel}')
    records = {}
    def walk(fd, relative):
        s = os.fstat(fd); mount_check(base/relative, s, device, mounts)
        records[str(relative)] = {'stat':signature(s), 'kind':'directory'}
        with os.scandir(fd) as iterator:
            names = sorted(e.name for e in iterator)
        for name in names:
            p = relative/name; s = os.stat(name, dir_fd=fd, follow_symlinks=False)
            mount_check(base/p, s, device, mounts)
            if stat.S_ISDIR(s.st_mode):
                child = os.open(name, FLAGS, dir_fd=fd)
                try:
                    require(signature(os.fstat(child)) == signature(s), f'Directory changed: {p}')
                    walk(child,p)
                finally:
                    os.close(child)
            elif stat.S_ISREG(s.st_mode):
                require(s.st_nlink == 1, f'Hardlinked file: {p}')
                records[str(p)] = {'stat':signature(s), 'kind':'file'}
            elif stat.S_ISLNK(s.st_mode):
                require(s.st_nlink == 1, f'Hardlinked symbolic link: {p}')
                records[str(p)] = {'stat':signature(s), 'kind':'symlink',
                                   'target':os.readlink(name, dir_fd=fd)}
            else:
                raise ValueError(f'Unexpected special entry: {p}')
        require(signature(os.fstat(fd)) == records[str(relative)]['stat'], f'Directory changed: {relative}')
    with directory(run,rel) as fd:
        walk(fd,Path(rel))
    return records


def task_roots(run, phase):
    """Match successful trace rows to exact independent task roots."""
    trace = sc.path_in(run,f'{phase}/reports/trace.tsv')
    with trace.open(newline='') as f:
        rows = list(csv.DictReader(f,delimiter='\t'))
    require(rows and all(r['status']=='COMPLETED' and r['exit']=='0' for r in rows),
            f'Unsuccessful task trace: {phase}')
    tasks = {}
    work = sc.path_in(run,f'{phase}/work',directory=True)
    for row in rows:
        h = row['hash']
        require(re.fullmatch(r'[a-f0-9]{2}/[a-f0-9]{6,30}',h), f'Invalid trace hash: {h}')
        bucket, prefix = h.split('/')
        sc.path_in(run,Path(phase)/'work'/bucket,directory=True)
        paths = [p for p in (work/bucket).iterdir() if p.name.startswith(prefix)]
        require(len(paths)==1 and re.fullmatch(r'[a-f0-9]{6,30}',paths[0].name), f'Missing/ambiguous task: {h}')
        rel = str(paths[0].relative_to(run))
        require(rel not in tasks, f'Duplicate task directory: {rel}')
        folder = sc.path_in(run,rel,directory=True)
        # Nextflow's fixed dotfiles are not valid manifest-relative paths.
        for name in ('.exitcode','.command.sh'):
            db.regular(folder/name)
        require((folder/'.exitcode').read_text().strip()=='0', f'Unconfirmed task exit: {rel}')
        cmd = (folder/'.command.sh').read_text()
        require(cmd.strip(), f'Empty task command: {rel}')
        tasks[rel] = {'trace':row,'command':cmd}
    return tasks


def regular_entries(records):
    return {p:v for p,v in records.items() if v['kind']=='file'}


def assert_staged(run, records, task_records):
    """Validate publications and identify exact workflow reports to retain.

    Only three controller-generated paths are exempt from task matching, and
    none of those paths is ever selected for deletion. Unknown paths, links
    and unexpected empty directories still block cleanup.
    """
    candidates = defaultdict(list)
    for p,v in regular_entries(task_records).items():
        candidates[(Path(p).name,v['stat'][5])].append(p)
    require(all(v['kind']!='symlink' for v in records.values()), 'Linked pending publication')
    files = regular_entries(records)
    require(files, 'Empty pending publication tree')
    # Only directories needed for the matched files are owned by this tree.
    needed = {str(parent) for path in files for parent in Path(path).parents if str(parent) != '.'}
    require(set(records)==set(files)|needed, 'Unrecognized empty pending publication directory')
    for p,v in files.items():
        if any(parent in Path(p).parents for parent in map(Path, REPORT_DIRS)):
            require(p in RETAINED_REPORTS, f'Unrecognized pending workflow report: {p}')
        if p in WORKFLOW_REPORTS:
            continue
        sources = candidates.get((Path(p).name,v['stat'][5]),[])
        require(sources, f'Unrecognized pending publication: {p}')
        digest = db.hash_file(sc.path_in(run,p))
        require(any(db.hash_file(sc.path_in(run,q))==digest for q in sources),
                f'Pending publication differs from task output: {p}')
    failed = f'{ex.STAGED}/input_check/mgx_failed_samples.txt'
    if failed in files:
        require(files[failed]['stat'][5]==0, 'Nonempty failed-sample report in completed run')
    return {p for p in files if p in RETAINED_REPORTS}


def split_staged(run, records, report_paths):
    """Keep reports in place; delete only whole disjoint verified subtrees.

    Direct regular-file publications, if any, are also retained when splitting
    to avoid introducing a new file-root deletion mechanism.
    """
    if not report_paths:
        return {ex.STAGED:records}, {}
    selected = {}; retained = {}
    for path, entry in records.items():
        p = Path(path)
        if p.parent != Path(ex.STAGED):
            continue
        if path in REPORT_DIRS or entry['kind']=='file':
            for q in regular_entries(records):
                if q==path or p in Path(q).parents:
                    retained[q] = sc.file_record(sc.path_in(run,q))
        else:
            selected[path] = {q:v for q,v in records.items() if q==path or p in Path(q).parents}
    require(report_paths <= set(retained), 'Workflow report would not be retained')
    return selected, retained


def assert_handoff(run, records, manifest):
    wanted = set(); dirs = { 'profiling-inputs' }
    for sample in manifest['processed']:
        root = Path('profiling-inputs')/sample; dirs.add(str(root))
        h = sc.json_file(run,root/'handoff.json')
        evidence = sc.json_file(run,Path(sc.ROOT)/sample/sc.MANIFEST)['evidence']['handoff']
        # The certificate adds verified read/task evidence to the original handoff.
        require(all(evidence.get(k)==v for k,v in h.items()) and
                h['sample']==sample and h['status']=='passed', f'Handoff evidence mismatch: {sample}')
        fq = root/f'{sample}.profiling.fastq.gz'
        require(sc.file_record(sc.path_in(run,fq))=={'size_bytes':h['input_bytes'],'sha256':h['input_sha256']},
                f'Changed profiling input: {sample}')
        wanted.update(map(str,(root/'handoff.json',fq)))
    require(set(records)==wanted|dirs and set(regular_entries(records))==wanted,
            'Unexpected profiling input entries')


def prepare(run, *, finalizing=False):
    """Fresh verified plan, under caller's lock; compact public report."""
    require(not sr.exists(run/START) and not sr.exists(run/DONE),
            'Cleanup already started/completed; retain evidence, do not retry automatically')
    audit = rr.audit(run, finalizing=finalizing)
    expected_state = 'cohort_verified_finalizing' if finalizing else 'cohort_verified'
    require(audit['state']==expected_state, 'Cleanup requires a verified complete cohort and exit 0 (or locked live finalization)')
    ids, protected = rr.snapshot(run)
    manifest = sc.json_file(run,ca.FINAL/ca.MANIFEST)
    _, _ = rr.sample_states(run,ids,protected,manifest)
    settings = dict(shlex.split(line)[1].split('=',1) for line in sc.path_in(run,'settings.env').read_text().splitlines())
    root = lp.safe_path(settings['RUN_ROOT'],'Recorded RUN_ROOT')
    require(run.parent in (root,root/'analysis'), 'Run is outside managed cleanup scope')
    mounts = rr.mount_points(); base = run.resolve()
    require(run.stat().st_uid==os.geteuid(), 'Run is not owned by current user')
    selected = {}; tasks = {}; retained = []; retained_publications = {}
    groups = {g['path']:g for g in audit['groups']}
    # Block the whole operation on unsafe/incomplete work or unexpected staging.
    require(all(g['classification']=='review_candidate_only' for g in groups.values()),
            'Unsafe/unverified temporary group: inspect retention audit; no deletion')
    for phase in rr.PHASES:
        rel = f'{phase}/work'
        if rel not in groups: continue
        phase_tasks = task_roots(run,phase)
        for path,evidence in sorted(phase_tasks.items()):
            imp.protect([run/path],protected)
            selected[path] = scan(run,path,mounts)
            tasks[path] = evidence
        # Never remove work roots/buckets, or any untraced task directories.
        for bucket in (run/rel).iterdir():
            if bucket.is_symlink() or not bucket.is_dir():
                retained.append(str(bucket.relative_to(run))); continue
            for p in bucket.iterdir():
                if str(p.relative_to(run)) not in phase_tasks:
                    retained.append(str(p.relative_to(run)))
    # Bind known primary tasks to the immutable certification evidence.
    # A trace alone is not enough to replace the previously certified command.
    evidence = list(manifest['tasks'].values())
    for sample in manifest['processed']:
        sample_evidence = sc.json_file(run,Path(sc.ROOT)/sample/sc.MANIFEST)['evidence']
        evidence.extend(sample_evidence[k] for k in ('preprocessing','metaphlan','humann'))
    for item in evidence:
        path=item['work_directory']
        if '/'.join(Path(path).parts[:2]) in groups:
            require(tasks.get(path)=={'trace':item['trace'],'command':item['command']},
                    f'Task evidence differs from certificate: {path}')
    for rel in ('profiling-inputs',ex.STAGED):
        if rel not in groups: continue
        require(manifest['processed'], f'Unexpected temporary data in all-reused run: {rel}')
        imp.protect([run/rel],protected)
        records = scan(run,rel,mounts)
        if rel=='profiling-inputs':
            assert_handoff(run,records,manifest)
            selected[rel]=records
        else:
            analysis = {p:v for k,entries in selected.items() if k.startswith('analysis/work/') for p,v in entries.items()}
            report_paths = assert_staged(run,records,analysis)
            staged, retained_publications = split_staged(run,records,report_paths)
            selected.update(staged)
    require(selected, 'No verified temporary roots to remove')
    # The roots must be disjoint, with all certificates outside their scope.
    require(not any(a!=b and Path(a) in Path(b).parents for a in selected for b in selected), 'Overlapping cleanup roots')
    # Explicitly record mount inventory only beneath this run (unrelated mounts
    # can legitimately change between planning and applying).
    body = {'schema_version':1,'run':str(run),'run_inode':signature(run.stat())[:2],
            'cohort_manifest_sha256':db.hash_file(run/ca.FINAL/ca.MANIFEST),
            'run_identity_sha256':db.hash_file(run/'run-identity.json'),
            'controller_exit_sha256':None if finalizing else db.hash_file(run/'controller.exit'),
            'mounts':sorted(str(p) for p in mounts if p==base or base in p.parents),
            'retained_untraced_entries':sorted(retained), 'roots':[]}
    if retained_publications:
        body['retained_publications'] = retained_publications
    for rel, records in sorted(selected.items()):
        files = list(regular_entries(records).values())
        body['roots'].append({'path':rel,'inventory_sha256':si.digest(records),
            'regular_files':len(files),'symlinks':sum(v['kind']=='symlink' for v in records.values()),
            'logical_bytes':sum(v['stat'][5] for v in files),
            'allocated_bytes_estimate':sum(v['stat'][8]*512 for v in files),
            'task_evidence_sha256':si.digest(tasks[rel]) if rel in tasks else None})
    return {**body,'plan_sha256':si.digest(body)}, selected, tasks


def erase(run, rel, records, original_inode):
    """Remove only inventoried entries, anchored at no-follow directory FDs.

    Requires stopped jobs and no external writer. Never dereference symlinks.
    Do not continue if a new entry, mount, or changed file is observed.
    """
    base = run.resolve(); device = run.stat().st_dev
    require(signature(run.stat())[:2]==original_inode,'Run directory replaced')
    mounts = rr.mount_points()
    require(scan(run,rel,mounts)==records, f'Cleanup inventory changed: {rel}')
    def checked(fd, name, p, *, changed_directory=False):
        s=os.stat(name,dir_fd=fd,follow_symlinks=False); entry=records[str(p)]
        mount_check(base/p,s,device,rr.mount_points())
        actual=signature(s); expected=entry['stat']
        # Child deletion changes parent directory mtime/size/link count.
        require(actual[:4]==expected[:4] if changed_directory else actual==expected,
                f'Cleanup entry changed: {p}')
        if entry['kind']=='symlink':
            require(os.readlink(name,dir_fd=fd)==entry['target'],f'Link changed: {p}')
    children=defaultdict(set)
    for key in records:
        p=Path(key); children[p.parent].add(p.name)
    def walk(parent,name,p):
        checked(parent,name,p)
        kind=records[str(p)]['kind']
        if kind!='directory':
            os.unlink(name,dir_fd=parent); return
        fd=os.open(name,FLAGS,dir_fd=parent)
        try:
            require(signature(os.fstat(fd))==records[str(p)]['stat'],f'Directory replaced: {p}')
            expected=children[p]
            require(set(os.listdir(fd))==expected,f'Unexpected directory contents: {p}')
            for child in sorted(expected): walk(fd,child,p/child)
            require(not os.listdir(fd),f'New entry during cleanup: {p}')
            checked(parent,name,p,changed_directory=True)
            os.rmdir(name,dir_fd=parent)
        finally:
            os.close(fd)
    p=Path(rel)
    if p.parent==Path('.'):
        fd=os.open(run,FLAGS)
        try: walk(fd,p.name,p)
        finally: os.close(fd)
    else:
        with directory(run,p.parent) as fd: walk(fd,p.name,p)


def scheduler_evidence(run, manifest, env):
    """Check all synchronous phase traces and a live Slurm user queue.

    Slurm native IDs are required for automatic cleanup only. The controller
    itself must still be in the queue; no scheduler cancellation is performed.
    A missing/ambiguous ID, unavailable scheduler or active child fails closed.
    """
    controller = env.get('SLURM_JOB_ID', '')
    require(re.fullmatch(r'[1-9][0-9]*', controller) is not None,
            'Automatic cleanup requires a Slurm controller job ID')
    phases = ['mount-probe', 'cohort-qc', 'cohort-functional']
    if manifest['processed']:
        phases += ['preprocessing', 'analysis']
    if any(sr.exists(run/p) for p in ('acquisition', 'construction')):
        phases += ['acquisition', 'construction']
    children = set(); traces = {}
    for phase in phases:
        path = sc.path_in(run, f'{phase}/reports/trace.tsv')
        before = db.hash_file(path)
        with path.open(newline='') as f:
            reader = csv.DictReader(f, delimiter='\t')
            require({'native_id','status','exit','hash'} <= set(reader.fieldnames or []),
                    f'Missing scheduler trace fields: {phase}')
            rows = list(reader)
        require(rows and all(r['status']=='COMPLETED' and r['exit']=='0' for r in rows),
                f'Unsuccessful scheduler trace: {phase}')
        for row in rows:
            jid = row['native_id']
            require(re.fullmatch(r'[1-9][0-9]*', jid or '') is not None and jid != controller and jid not in children,
                    f'Invalid/duplicate child job ID in {phase}: {jid}')
            children.add(jid)
        require(db.hash_file(path)==before, f'Scheduler trace changed: {phase}')
        traces[phase] = before
    # Include all states (the default omits some nonterminal states). A
    # COMPLETED record is OK; absent child IDs have left the live scheduler.
    # Ignore unrelated jobs. Disable SQUEUE_* filters inherited from the user.
    command = ['squeue','--noheader','--all','--local','--states=all',
               f'--user={os.geteuid()}','--format=%i|%T']
    query_env = {k:v for k,v in os.environ.items() if not k.startswith('SQUEUE_')}
    for attempt in range(3):
        try:
            output = subprocess.run(command, check=True, capture_output=True, text=True,
                                    timeout=30, env=query_env).stdout
        except subprocess.CalledProcessError as exc:
            raise ValueError(f'Slurm queue query failed ({exc.returncode}): {(exc.stderr or "").strip()[:1000]}') from exc
        states = defaultdict(set)
        for line in output.splitlines():
            if not line.strip():
                continue
            fields = line.strip().split('|')
            require(len(fields)==2, f'Unexpected squeue output: {line}')
            token, state = (f.strip() for f in fields)
            match = re.fullmatch(r'([1-9][0-9]*)(?:[_+].+)?', token)
            require(match is not None and re.fullmatch(r'[A-Z_]+',state) is not None,
                    f'Unexpected squeue job identifier/state: {line}')
            states[match.group(1)].add(state)
        require(states.get(controller)=={'RUNNING'}, 'Current Slurm controller not found running in live queue')
        active = {j for j in children if states.get(j,set()) - {'COMPLETED'}}
        if not active:
            break
        # Nextflow may have read .exitcode shortly before Slurm epilogues
        # finish. A short, bounded drain check is not a scheduler quota poll.
        if attempt < 2 and all(states[j] <= {'COMPLETING','COMPLETED'} for j in active):
            time.sleep(5)
            continue
        raise ValueError('Child jobs still active or not successful: '+', '.join(sorted(active)))
    return {'controller_job_id':controller,'child_job_ids':sorted(children,key=int),
            'trace_sha256':traces,'scheduler_query':command,
            'child_states':{j:sorted(states.get(j,set())) for j in sorted(children,key=int)}}


def execute_plan(run, plan, records, tasks, *, inputs=None):
    """Shared deletion implementation; caller owns exclusive lock."""
    expected=plan['plan_sha256']
    # A durable write-once receipt precedes the first deletion. If any
    # deletion or final verification fails, leave it and refuse retries.
    ex.exclusive_json(run,START,{'plan':plan,'tasks':tasks,'status':'started'})
    # Publications first: retain task source copies until they are removed.
    order=sorted(records,key=lambda p:('/work/' in p,p))
    for path in order:
        erase(run,path,records[path],plan['run_inode'])
    for path,record in plan.get('retained_publications',{}).items():
        require(sc.file_record(sc.path_in(run,path))==record, f'Retained publication changed: {path}')
    final=ca.verify_final(run)
    require(db.hash_file(run/ca.FINAL/ca.MANIFEST)==plan['cohort_manifest_sha256'], 'Final cohort certificate changed')
    rr.snapshot(run)
    if inputs is None:
        require(db.hash_file(run/'controller.exit')==plan['controller_exit_sha256'], 'Controller exit changed')
    else:
        require(not sr.exists(run/'controller.exit'), 'Controller exit appeared during finalization')
        for record in inputs.values():
            si.verify_unchanged(record)
    result={'schema_version':1,'status':'cleanup_complete','run':str(run),'plan_sha256':expected,
            'removed_roots':order,'certified_samples':final['sample_order'],
            'cohort_manifest_sha256':plan['cohort_manifest_sha256'],
            'removed_logical_bytes':sum(x['logical_bytes'] for x in plan['roots']),
            'removed_allocated_bytes_estimate':sum(x['allocated_bytes_estimate'] for x in plan['roots'])}
    if plan.get('retained_publications'):
        result['retained_publications'] = plan['retained_publications']
    if inputs is not None:
        result['automatic_controller'] = plan['automatic_controller']
        result['raw_input_verification'] = 'passed'
    ex.exclusive_json(run,DONE,result)
    return result


def apply(run, expected, *, jobs_stopped=False):
    require(jobs_stopped,'Explicit confirmation of stopped controller and child jobs required')
    with imp.lock(run,True):
        plan,records,tasks=prepare(run)
        require(plan['plan_sha256']==expected,'Cleanup plan changed; review a new plan')
        return execute_plan(run,plan,records,tasks)


def automatic(run, here, env, *, inherited_fd=9):
    """Only the synchronous controller calls this after cohort publish.

    No fabricated exit record and no release/reacquisition of the run lock.
    The controller EXIT trap records the real exit status after this returns.
    """
    with imp.lock(run,True,inherited_fd=inherited_fd):
        sc.path_in(run,'controller.started')
        require(not sr.exists(run/'controller.exit'), 'Controller exit already recorded')
        data,_,_ = ex.load(run,here)
        plan,records,tasks = prepare(run,finalizing=True)
        # prepare already fully verified every certified file. Bind this
        # lightweight re-read to that exact manifest, avoiding another
        # multi-GB permanent-output hash pass before deletion.
        manifest,digest = db.read_json(sc.path_in(run,ca.FINAL/ca.MANIFEST))
        require(digest==plan['cohort_manifest_sha256'], 'Cohort manifest changed during finalization')
        require(set(data['inputs'])==set(manifest['sample_order']), 'Raw input inventory mismatch')
        evidence = scheduler_evidence(run,manifest,env)
        # The trace used for ownership must be the same trace just verified
        # against the scheduler, including its native IDs.
        for phase,digest in evidence['trace_sha256'].items():
            path = sc.path_in(run,f'{phase}/reports/trace.tsv')
            require(db.hash_file(path)==digest, f'Scheduler trace changed: {phase}')
            if phase in rr.PHASES:
                current = task_roots(run,phase)
                require(current=={p:t for p,t in tasks.items() if p.startswith(phase+'/work/')},
                        f'Cleanup task ownership changed: {phase}')
        plan['automatic_controller'] = evidence
        plan['plan_sha256'] = si.digest({k:v for k,v in plan.items() if k!='plan_sha256'})
        return execute_plan(run,plan,records,tasks,inputs=data['inputs'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run',required=True)
    p.add_argument('--apply',action='store_true')
    p.add_argument('--expect-plan-sha256')
    p.add_argument('--jobs-stopped',action='store_true')
    p.add_argument('--controller-finalize',action='store_true')
    p.add_argument('--alpine-dir')
    args=p.parse_args()
    try:
        run=lp.safe_path(args.run,'Run')
        if args.controller_finalize:
            require(not args.apply and not args.jobs_stopped and args.expect_plan_sha256 is None, 'Manual options cannot be combined with controller finalization')
            here=lp.safe_path(args.alpine_dir,'Alpine directory')
            report=automatic(run,here,os.environ)
        elif args.apply:
            require(args.alpine_dir is None, 'Alpine directory is only used for controller finalization')
            si.sha256(args.expect_plan_sha256,'Expected plan SHA256')
            report=apply(run,args.expect_plan_sha256,jobs_stopped=args.jobs_stopped)
        else:
            require(not args.jobs_stopped and args.expect_plan_sha256 is None and args.alpine_dir is None,'Apply options require --apply')
            with imp.lock(run,False): report,_,_=prepare(run)
        print(json.dumps(report,indent=2,sort_keys=True))
    except (OSError,ValueError,KeyError,TypeError,lp.PreflightError,db.DatabaseError,subprocess.SubprocessError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr); return 2
    return 0


if __name__=='__main__':
    os.umask(0o077)
    sys.exit(main())
