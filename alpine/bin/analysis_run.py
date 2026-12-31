#!/usr/bin/env python3
"""006C-2 pilot run planning and provenance; never mutate input or reference data."""
import argparse
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

import database_manager as db
import launcher_preflight as lp

SETTINGS = ('DB_ROOT','DB_VERSION','RUN_ROOT','PROFILE_SIF','SLURM_ACCOUNT',
            'SLURM_PARTITION','SLURM_QOS','SLURM_LONG_QOS','CONTROLLER_TIME',
            'CONTROLLER_CPUS','CONTROLLER_MEM','QUEUE_SIZE','NEXTFLOW_MODULE',
            'NEXTFLOW_BIN','NXF_VER','BIND_ROOTS','PREPROCESS_SIF')
FILES = ('samplesheet.csv','reference-lock.yaml','settings.env','input-paths.json','initial-status.json')


PROFILES = {'integration_only':'smoke.yaml','profiling_only':'smoke.yaml','functional_pilot':'functional-pilot.yaml','preprocessing_pilot':'preprocessing-pilot.json','integrated_pilot':'functional-pilot.yaml','analysis_plan':'functional-pilot.yaml','analysis_test':'functional-pilot.yaml','analysis':'functional-pilot.yaml'}
EXECUTABLE_ANALYSIS = ('analysis_test', 'analysis')
FULL_DEPTH = ('analysis_plan', *EXECUTABLE_ANALYSIS)
EXECUTION_OPTIONS = 'execution-options.json'
PROJECT_SITE = 'project-site.env'

def profiles(mode):
    return (PROFILES[mode], 'preprocessing-pilot.json') if mode in ('integrated_pilot', *FULL_DEPTH) else (PROFILES[mode],)

def snapshot_files(mode):
    if mode in FULL_DEPTH:
        import analysis_resources as resources
        return (*FILES, *profiles(mode), *resources.SNAPSHOTS, *((EXECUTION_OPTIONS,) if mode in EXECUTABLE_ANALYSIS else ()))
    return (*FILES, *profiles(mode))


def identity_snapshot_files(identity):
    """Historical snapshots retain their original exact inventory."""
    names = snapshot_files(identity['mode'])
    if 'project' in identity:
        need(identity['mode'] in FULL_DEPTH, 'Project snapshots require full-depth mode')
        lp.safe_path(identity['project'], 'Recorded project')
        names = (*names, PROJECT_SITE)
    return names


def need(test, msg):
    lp.require(test,msg)


def git_commit(repo):
    def git(*args):
        return subprocess.check_output(['git','-C',str(repo),*args],text=True).strip()
    need(not git('status','--porcelain','--untracked-files=no'), 'Commit tracked workflow changes before submission')
    return git('rev-parse','HEAD')


def contains(root, path):
    # Resolve only for safety comparisons, never to construct tool prefixes.
    root, path = root.resolve(), path.resolve()
    if root == path or root in path.parents:
        return True
    if root.exists():
        return any(p.exists() and p.samefile(root) for p in (path,*path.parents))
    return False


def overlap(a,b):
    return contains(a,b) or contains(b,a)


def input_paths(sheet, explicit_root=None, full_depth=False):
    reads = []
    with sheet.open(newline='',encoding='utf-8-sig') as f:
        reader=csv.DictReader(f)
        need(reader.fieldnames == ['sample','assay','read_1','read_2'], 'Use native four-column sample sheet from generate_samplesheet.py')
        for row in reader:
            if full_depth:
                need(None not in row and all(v is not None for v in row.values()) and row['assay']=='mgx', 'Use complete MGX sample rows')
                need(row['sample'] not in ('summary','reports'), 'Reserved sample ID')
            for key in ('read_1','read_2'):
                if row[key]:
                    p=lp.safe_path(row[key],key)
                    need(p.is_file() and os.access(p,os.R_OK), f'Unreadable input: {p}')
                    reads.append(p)
    need(reads,'No reads')
    count=lp.check_sheet.validate(sheet)
    if full_depth:
        need(bool(explicit_root), 'Full-depth analysis requires --reads-root')
        need(len({(p.stat().st_dev,p.stat().st_ino) for p in reads})==len(reads), 'FASTQ inode reused')
    else:
        need(len(reads)<=6 and count<=3,'Development pilot limited to three samples; do not use production data')
    roots = {p.parent for p in reads}
    if explicit_root:
        root=lp.safe_path(explicit_root,'--reads-root')
        need(root.is_dir() and all(contains(root,p) for p in reads),'--reads-root must contain all FASTQs')
        roots.add(root)
    # Include symlink targets in protection; ordinary aliases may resolve to @.
    roots |= {p.resolve().parent for p in reads}
    return reads,roots


def validate_paths(env,here,sheet,outdir=None,reads_root=None,full_depth=False):
    here=Path(here); sheet=Path(sheet)
    parent=lp.safe_path(outdir or str(Path(env['RUN_ROOT'])/'analysis'),'Analysis parent')
    roots=[Path(env['RUN_ROOT']),Path(env['DB_ROOT']),parent]
    reads,raw=input_paths(sheet,reads_root,full_depth)
    need(all(not overlap(source,here.parent) for source in raw),'Pilot reads must be outside the workflow repository')
    for target in roots:
        for source in raw:
            need(not overlap(source,target),f'Output/reference/cache path overlaps raw input directory: {target} / {source}')
    for target in [Path(env['DB_ROOT']),here.parent,Path(env['PROFILE_SIF'])]:
        need(not overlap(parent,target),f'Analysis parent overlaps protected path: {target}')
    lp.writable_parent(parent,'Analysis parent')
    mem=env['CONTROLLER_MEM']; time=env['CONTROLLER_TIME']
    need(re.fullmatch(r'[1-9][0-9]*G',mem) is not None and int(mem[:-1])<=250,'CONTROLLER_MEM must be positive GiB <=250G')
    match=re.fullmatch(r'([1-7])-([0-2][0-9]):([0-5][0-9]):([0-5][0-9])',time)
    need(match is not None,'CONTROLLER_TIME must use D-HH:MM:SS for cpu-long')
    days,h,m,s=map(int,match.groups())
    need(h<24 and 86400 < days*86400+h*3600+m*60+s <= 7*86400,'Controller cpu-long requires >24h and <=7d')
    return parent,reads,raw


def qc_image(env,here,parent,raw,project_values=None):
    image=lp.safe_path(env.get('PREPROCESS_SIF',''),'PREPROCESS_SIF')
    need(not overlap(image,Path(env['PROFILE_SIF'])),'Use a separate QC image, not the profiling SIF')
    need(not any(overlap(image,p) for p in [*raw,parent,Path(env['RUN_ROOT']),Path(env['DB_ROOT']),Path(here).parent]),'QC image overlaps protected run/input/reference path')
    if project_values is not None:
        import container_release as cr
        return cr.verify(here, project_values, 'PREPROCESS', image)
    return {'preprocess_sif':str(image),'preprocess_sif_sha256':lp.image_identity(image)}


def resource_data(env, path):
    import analysis_resources as resources
    data=resources.load(lp.safe_path(str(path or ''),'--resources'))
    # A task longer than its controller allocation can never be completed by it.
    d,hms=env['CONTROLLER_TIME'].split('-'); h,m,s=map(int,hms.split(':'))
    controller_seconds=int(d)*86400+h*3600+m*60+s
    need(all(r['time_minutes']*60 < controller_seconds for phase in resources.PHASES for r in data[phase]['processes'].values()), 'Individual task time must be shorter than controller allocation')
    return data


def execution_options(mode, sources=None, no_reuse=False):
    need(not (sources and no_reuse), 'Choose --reuse-from or --no-reuse, not both')
    need(mode in EXECUTABLE_ANALYSIS or not (sources or no_reuse), 'Reuse options require executable --analysis')
    return {'source_runs': [] if no_reuse else [str(lp.safe_path(p, 'Previous run')) for p in sources] if sources else None}


def create(env,here,sheet,initial,outdir=None,name=None,reads_root=None,integration_only=False,functional_pilot=False,preprocessing_pilot=False,integrated_pilot=False,analysis_plan=False,resource_path=None,analysis_test=False,reuse_from=None,no_reuse=False,analysis=False,project_config=None):
    need(sum((integration_only,functional_pilot,preprocessing_pilot,integrated_pilot,analysis_plan,analysis_test,analysis))<=1,'Conflicting pilot modes')
    mode='analysis' if analysis else 'analysis_test' if analysis_test else 'analysis_plan' if analysis_plan else 'integrated_pilot' if integrated_pilot else 'preprocessing_pilot' if preprocessing_pilot else 'functional_pilot' if functional_pilot else 'integration_only' if integration_only else 'profiling_only'
    options=execution_options(mode,reuse_from,no_reuse)
    full_depth=mode in FULL_DEPTH
    parent,reads,raw=validate_paths(env,here,sheet,outdir,reads_root,full_depth)
    for source in options['source_runs'] or []:
        need(not any(overlap(Path(source),p) for p in raw), 'Previous run overlaps raw inputs')
    if project_config is not None:
        import project_runtime as pr
        need(full_depth and outdir is None and resource_path is None and not reuse_from,
             'Project execution derives resources, output and reuse scope')
        need(env == pr.runtime_settings(project_config.settings, project_config.root,
                                       project_config.analysis_files['resources.json']) and
             reads_root == str(project_config.raw_root), 'Inconsistent project configuration')
        pr.validate_paths(project_config.settings, project_config.root, here, parent)
        data = pr.resource_values(project_config.analysis_files['resources.json'])
    else:
        need(bool(resource_path)==full_depth, 'Resource file is required for full-depth analysis modes')
        data=resource_data(env,resource_path) if full_depth else None
    here=Path(here); repo=here.parent; sheet=Path(sheet)
    if preprocessing_pilot or integrated_pilot or full_depth:
        initial=initial | qc_image(env,here,parent,raw,
                                   project_values=project_config.settings if project_config is not None else None)
    if project_config is not None:
        import container_release as cr
        # The project preflight measured the profiling image already. Check its
        # captured release identity without rereading a multi-GB image.
        cr.verify_capture(here, project_config.settings, 'PROFILE', initial)
    name=name or (mode if full_depth else 'pilot')
    need(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',name) is not None,'Unsafe --run-name')
    commit=git_commit(repo)
    parent.mkdir(parents=True,exist_ok=True)
    run=Path(tempfile.mkdtemp(prefix=name+'_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_',dir=parent))
    prov=run/'provenance'; prov.mkdir()
    shutil.copyfile(sheet,run/'samplesheet.csv')
    need(lp.check_sheet.validate(run/'samplesheet.csv')==initial['sample_count'],'Sample sheet changed during submission')
    need(input_paths(run/'samplesheet.csv',reads_root,full_depth)==(reads,raw),'Input paths changed during submission')
    for profile in profiles(mode):
        if project_config is None:
            shutil.copyfile(here/'conf'/profile,run/profile)
        else:
            source = {'functional-pilot.yaml':'profiling.yaml',
                      'preprocessing-pilot.json':'preprocessing.json'}[profile]
            (run/profile).write_bytes(project_config.analysis_files[source])
    if full_depth:
        import analysis_resources as resources
        resources.snapshot(data,run,here)
        if project_config is not None:
            (run/'resources.json').write_bytes(project_config.analysis_files['resources.json'])
            (run/PROJECT_SITE).write_bytes(project_config.site_bytes)
    if mode in EXECUTABLE_ANALYSIS:
        db.atomic_json(run/EXECUTION_OPTIONS,options)
        (run/'controller.lock').touch(exist_ok=False)
    shutil.copyfile(here/'conf/references/v1.yaml',run/'reference-lock.yaml')
    (run/'settings.env').write_text(''.join(f'export {k}={shlex.quote(env.get(k,"v1" if k=="DB_VERSION" else ""))}\n' for k in SETTINGS))
    db.atomic_json(run/'input-paths.json',{'reads':[str(p) for p in reads],'roots':sorted(map(str,raw)),'reads_root':reads_root})
    db.atomic_json(run/'initial-status.json',initial)
    identity={'commit':commit,'repo':str(repo),'mode':mode}
    if project_config is not None:
        identity['project']=str(project_config.root)
    identity['files']={f:db.hash_file(run/f) for f in identity_snapshot_files(identity)}
    db.atomic_json(run/'run-identity.json',identity)
    need(db.hash_file(run/'reference-lock.yaml')==initial['reference']['lock_sha256'],'Lock changed during submission')
    print(run)
    return run


def verify(run,here):
    identity=db.read_json(run/'run-identity.json')[0]
    need(identity['repo']==str(here.parent) and identity['commit']==git_commit(here.parent),'Workflow revision changed; use a fresh run')
    need(identity['mode'] in PROFILES and set(identity['files'])==set(identity_snapshot_files(identity)),'Invalid run identity')
    for name,sha in identity['files'].items():
        if 'project' in identity: db.regular(run/name)
        need(db.hash_file(run/name)==sha,f'Run input changed: {name}')
    need(db.hash_file(here/'conf/references/v1.yaml')==db.hash_file(run/'reference-lock.yaml'),'Reference lock changed')
    return identity


def inspect_run_site(run,here,env,identity=None):
    identity = identity or verify(run,here)
    if 'project' not in identity:
        return lp.inspect_site(env,here,run/'samplesheet.csv')
    import project_runtime as pr
    values = pr.verify_context(run,here,identity,env)
    status = pr.inspect_site(values,env,here,run/'samplesheet.csv')
    prior = db.read_json(run/'initial-status.json')[0]
    import container_release as cr
    need(cr.same_capture(prior, status, 'PROFILE') and
         status['reference']['lock_sha256'] == prior['reference']['lock_sha256'],
         'SIF or reference lock changed after project submission')
    if prior['reference']['state'] == 'ready':
        need(status['reference']['state'] == 'ready' and
             status['reference']['manifest_sha256'] == prior['reference']['manifest_sha256'],
             'Previously ready reference changed; stop without recovery')
    return status


def ready(run,here,env):
    identity=verify(run,here)
    prior=db.read_json(run/'initial-status.json')[0]
    status=inspect_run_site(run,here,env,identity)
    need(status['action']=='reuse','Reference release not ready; analysis gated')
    need(status['profile_sif_sha256']==prior['profile_sif_sha256'],'SIF changed after submission')
    old=prior['reference']; new=status['reference']
    need(old['lock_sha256']==new['lock_sha256'],'Reference lock changed after submission')
    if old['state']=='ready':
        need(old['manifest_sha256']==new['manifest_sha256'],'Previously ready release changed; stop')
    release=Path(new['release'])
    m=db.Manager(Path(env['DB_ROOT']),env['DB_VERSION'],lock_dir=here/'conf/references') if 'project' in identity else db.Manager(Path(env['DB_ROOT']),env['DB_VERSION'])
    with m.guard():
        need(m._inspect()[0]==new,'Reference changed while recording provenance')
        shutil.copyfile(m.manifest,run/'provenance/database-manifest.json')
        need(db.hash_file(run/'provenance/database-manifest.json')==new['manifest_sha256'],'Manifest changed')
    db.atomic_json(run/'provenance/reference-status.json',new)
    inputs=db.read_json(run/'input-paths.json')[0]
    _,reads,roots=validate_paths(env,here,run/'samplesheet.csv',str(run.parent),inputs['reads_root'],identity['mode'] in FULL_DEPTH)
    need([str(p) for p in reads]==inputs['reads'] and sorted(map(str,roots))==inputs['roots'],'Input paths changed after submission')
    # Only this run is writable. Explicit readonly mounts override any raw
    # aliases; disable automatic mounts to avoid Nextflow adding rw inputs.
    mounts={}
    def mount(p,mode,aliases=True):
        for q in {p,p.resolve()} if aliases else {p}:
            text=str(q)
            need(re.fullmatch(r'/[A-Za-z0-9_./@-]+',text) is not None and text!='/',f'Unsupported mount alias: {q}')
            need(text not in mounts or mounts[text]==mode,f'Conflicting bind modes: {text}')
            mounts[text]=mode
    mount(run,'rw'); mount(here.parent,'ro')
    for root in roots: mount(root,'ro')
    mount(release,'ro')
    binds=[f'{p}:{p}:{mode}' for p,mode in sorted(mounts.items())]+[f'{release}:/db:ro']
    binds.extend([f'{run}/runtime/tmp:/tmp:rw',f'{run}/runtime/var-tmp:/var/tmp:rw'])
    options='--cleanenv --no-mount home,cwd,hostfs,bind-paths,tmp --env TMPDIR=/tmp,PYTHONNOUSERSITE=1 --bind '+','.join(binds)
    component_paths={name:'/db/'+spec['path']+'/data' for name,spec in m.components.items()}
    db.atomic_json(run/'provenance/bind-plan.json',{'run_options':options,'components':component_paths,'raw_roots':sorted(map(str,roots)),'reads':inputs['reads'],'mode':identity['mode'],'release':str(release),'run':str(run),'tmp':str(run/'runtime/tmp'),'var_tmp':str(run/'runtime/var-tmp')})
    values={'BB_RUN_OPTIONS':options,'METAPHLAN_DB':component_paths['metaphlan'],'CHOCO_DB':component_paths['chocophlan'],
            'UNIREF_DB':component_paths['uniref90'],'UTILITY_DB':component_paths['utility_mapping']}
    (run/'binds.env').write_text(''.join(f'export {k}={shlex.quote(v)}\n' for k,v in values.items()))
    print(json.dumps(status,sort_keys=True,indent=2))


def check_qc_image(run,here,env):
    initial=db.read_json(run/'initial-status.json')[0]
    paths=db.read_json(run/'input-paths.json')[0]
    identity=db.read_json(run/'run-identity.json')[0]
    values=None
    if 'project' in identity:
        import project_config as pc
        values=pc.parse_site((run/PROJECT_SITE).read_bytes())
    current=qc_image(env,here,run.parent,{Path(p) for p in paths['roots']},project_values=values)
    need(all(initial.get(k)==v for k,v in current.items()),'QC image changed after submission (including release identity)')


def check_config(run,env,qc=False,functional=False):
    """Fail closed if effective Nextflow settings do not match the bind plan."""
    text=(run/'provenance'/('preprocessing-config.txt' if qc else 'functional-tables-config.txt' if functional else 'nextflow-config.txt')).read_text()
    expected={'process.executor':'slurm','process.container':env['PREPROCESS_SIF' if qc else 'PROFILE_SIF'],
              'apptainer.enabled':'true','apptainer.autoMounts':'false',
              'apptainer.runOptions':env['BB_RUN_OPTIONS'],
              'params.metaphlan_db':env['METAPHLAN_DB'],
              'params.humann_db_chocophlan':env['CHOCO_DB'],
              'params.humann_db_protein':env['UNIREF_DB'],
              'params.humann_db_utilitymapping':env['UTILITY_DB'],
              'params.metaphlan_db_location':'container','params.humann_db_location':'container'}
    for key,value in expected.items():
        matches=re.findall(r'^'+re.escape(key)+r'\s*=\s*(.*?)\s*$',text,re.M)
        need(len(matches)==1 and matches[0].strip("'\"")==value,f'Effective Nextflow configuration mismatch: {key}; inspect provenance/nextflow-config.txt')


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('action',choices=['validate','create','verify','ready','config-check','qc-image-check','qc-config-check','functional-config-check','project-preflight']); p.add_argument('--alpine-dir',required=True); p.add_argument('--input'); p.add_argument('--outdir'); p.add_argument('--run-name'); p.add_argument('--reads-root'); p.add_argument('--run'); p.add_argument('--integration-only',action='store_true'); p.add_argument('--functional-pilot',action='store_true'); p.add_argument('--preprocessing-pilot',action='store_true'); p.add_argument('--integrated-pilot',action='store_true'); p.add_argument('--analysis-plan',action='store_true'); p.add_argument('--resources'); p.add_argument('--analysis-test',action='store_true'); p.add_argument('--analysis',action='store_true'); p.add_argument('--reuse-from',action='append'); p.add_argument('--no-reuse',action='store_true'); a=p.parse_args()
    try:
        here=Path(a.alpine_dir)
        if a.action=='validate':
            full_depth=a.analysis_plan or a.analysis_test or a.analysis
            need(sum((a.integration_only,a.functional_pilot,a.preprocessing_pilot,a.integrated_pilot,a.analysis_plan,a.analysis_test,a.analysis))<=1,'Conflicting run modes')
            options=execution_options('analysis' if a.analysis else 'analysis_test' if a.analysis_test else 'other',a.reuse_from,a.no_reuse)
            parent,_,raw=validate_paths(os.environ,here,Path(a.input),a.outdir,a.reads_root,full_depth)
            for source in options['source_runs'] or []:
                need(not any(overlap(Path(source),p) for p in raw),'Previous run overlaps raw inputs')
            need(bool(a.resources)==full_depth,'Resource file is required for full-depth analysis modes')
            if full_depth: resource_data(os.environ,a.resources)
            if a.preprocessing_pilot or a.integrated_pilot or full_depth: qc_image(os.environ,here,parent,raw)
        elif a.action=='create': create(os.environ,here,Path(a.input),json.load(sys.stdin),a.outdir,a.run_name,a.reads_root,a.integration_only,a.functional_pilot,a.preprocessing_pilot,a.integrated_pilot,a.analysis_plan,a.resources,a.analysis_test,a.reuse_from,a.no_reuse,a.analysis)
        elif a.action=='verify': verify(Path(a.run),here)
        elif a.action=='project-preflight':
            identity=verify(Path(a.run),here)
            need('project' in identity, 'Project snapshot required')
            print(json.dumps(inspect_run_site(Path(a.run),here,os.environ,identity),sort_keys=True,indent=2))
        elif a.action=='ready': ready(Path(a.run),here,os.environ)
        elif a.action=='qc-image-check': check_qc_image(Path(a.run),here,os.environ)
        else: check_config(Path(a.run),os.environ,a.action=='qc-config-check',a.action=='functional-config-check')
    except (lp.PreflightError,db.DatabaseError,OSError,ValueError,KeyError,TypeError,subprocess.CalledProcessError) as e:
        print(f'ERROR: {e}',file=sys.stderr); return 2
    return 0

if __name__=='__main__': sys.exit(main())
