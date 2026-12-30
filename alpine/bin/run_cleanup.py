#!/usr/bin/env python3
"""009C-4-2: explicit, reviewed cleanup of certified managed runs.

No automatic controller invocation, in-place resume or cleanup of failed runs.
Run on a compute node after confirming all jobs for this run have stopped.
"""
import argparse
import csv
from collections import defaultdict
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shlex
import stat
import sys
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


def prepare(run):
    """Fresh verified plan, under caller's lock; compact public report."""
    require(not sr.exists(run/START) and not sr.exists(run/DONE),
            'Cleanup already started/completed; retain evidence, do not retry automatically')
    audit = rr.audit(run)
    require(audit['state']=='cohort_verified', 'Cleanup requires a verified complete cohort and exit 0')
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
            'controller_exit_sha256':db.hash_file(run/'controller.exit'),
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


def apply(run, expected, *, jobs_stopped=False):
    require(jobs_stopped,'Explicit confirmation of stopped controller and child jobs required')
    with imp.lock(run,True):
        plan,records,tasks=prepare(run)
        require(plan['plan_sha256']==expected,'Cleanup plan changed; review a new plan')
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
        require(db.hash_file(run/'controller.exit')==plan['controller_exit_sha256'], 'Controller exit changed')
        result={'schema_version':1,'status':'cleanup_complete','run':str(run),'plan_sha256':expected,
                'removed_roots':order,'certified_samples':final['sample_order'],
                'cohort_manifest_sha256':plan['cohort_manifest_sha256'],
                'removed_logical_bytes':sum(x['logical_bytes'] for x in plan['roots']),
                'removed_allocated_bytes_estimate':sum(x['allocated_bytes_estimate'] for x in plan['roots'])}
        if plan.get('retained_publications'):
            result['retained_publications'] = plan['retained_publications']
        ex.exclusive_json(run,DONE,result)
        return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run',required=True)
    p.add_argument('--apply',action='store_true')
    p.add_argument('--expect-plan-sha256')
    p.add_argument('--jobs-stopped',action='store_true')
    args=p.parse_args()
    try:
        run=lp.safe_path(args.run,'Run')
        if args.apply:
            si.sha256(args.expect_plan_sha256,'Expected plan SHA256')
            report=apply(run,args.expect_plan_sha256,jobs_stopped=args.jobs_stopped)
        else:
            require(not args.jobs_stopped and args.expect_plan_sha256 is None,'Apply options require --apply')
            with imp.lock(run,False): report,_,_=prepare(run)
        print(json.dumps(report,indent=2,sort_keys=True))
    except (OSError,ValueError,KeyError,TypeError,lp.PreflightError,db.DatabaseError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr); return 2
    return 0


if __name__=='__main__':
    os.umask(0o077)
    sys.exit(main())
