"""Project lifecycle with real engine and sealed toy references.
Only biological outputs, tool calls and Slurm queue are simulated.
"""
import csv
import contextlib
import fcntl
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_project_runtime import engine, BASE
from test_project_config import site
from test_sample_reuse import case, inventory
from test_analysis_execution import fake_phase
from test_cohort_aggregation import complete_accounting, mock_multiqc, mock_humann, record_task
from test_automatic_cleanup import queue_mock
from test_analysis_run import BUILDER
import analysis_execution as ex
import analysis_run as ar
import cohort_aggregation as ca
import database_manager as db
import functional_tables as ft
import project_config as pc
import project_init as pi
import project_run as launch
import project_runtime as pr
import run_cleanup as rc
import run_retention as rr
import sample_completion as sc
import sample_identity as si
import sample_import as imp


@pytest.fixture
def project_pair(engine, case):
    c,a=engine
    lock_path=c.here/'conf/references/v1.yaml'
    lock=json.loads(lock_path.read_text())
    mappings=('map_ko_uniref90.txt.gz','map_level4ec_uniref90.txt.gz')
    lock['components']['utility_mapping']['required'].extend(mappings)
    db.atomic_json(lock_path,lock)
    shutil.copyfile(BASE/'conf'/si.VERSION_FILE,c.here/'conf'/si.VERSION_FILE)
    subprocess.run(['git','-C',str(c.repo),'add','.'],check=True)
    subprocess.run(['git','-C',str(c.repo),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','toy mapping fixture'],check=True)
    c.m=db.Manager(Path(c.env['DB_ROOT']),lock_dir=lock_path.parent)
    builder=BUILDER+'''\nif n == 'utility_mapping':\n    for name in %r:\n        (p/'data'/name).write_text('mock mapping')\n''' % (mappings,)
    for n in c.m.components: c.m.build_component(n,[sys.executable,'-c',builder])
    c.m.finalize()
    b=pi.initialize(c.base/'other-project',c.here)
    for root in (a,b):
        site(root,READS_ROOT=case.raw,READ_TYPE='single',DB_ROOT=c.env['DB_ROOT'],DB_POLICY='reuse-only',SLURM_ACCOUNT='test',PROFILE_SIF=c.image,PREPROCESS_SIF=c.base/'qc.sif')
        for filename,names in [('pilot.csv',('pe',)),('cohort.csv',('pe','se'))]:
            with (root/'samplesheets'/filename).open('w',newline='') as f:
                writer=csv.DictWriter(f,fieldnames=si.FIELDS); writer.writeheader()
                writer.writerows([row for row in case.rows if row['sample'] in names])
    complete_accounting(case,('pe','se'))
    (c.here/'site.env').write_text('invalid legacy config (\n')
    return c,case,a,b


def task_trace(run,phase,start):
    # IDs and exit evidence must be present BEFORE certification.
    trace=run/phase/'reports/trace.tsv'
    with trace.open(newline='') as f:
        reader=csv.DictReader(f,delimiter='\t'); rows=list(reader); fields=reader.fieldnames
    with trace.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=[*fields,'native_id'],delimiter='\t'); writer.writeheader()
        for i,row in enumerate(rows):
            task=next((run/phase/'work').glob(row['hash']+'*'))
            (task/'.exitcode').write_text('0\n')
            writer.writerow(dict(row,native_id=str(start+i)))


def mount_probe(run,raw):
    reports=run/'mount-probe/reports'; reports.mkdir(parents=True)
    db.atomic_json(reports/'mount-probe.json',{'status':'passed','work_writable':True})
    task=run/'mount-probe/work/ab/123456abcdef'; task.mkdir(parents=True)
    (task/'.command.sh').write_text('synthetic probe\n')
    (task/'raw-link').symlink_to(raw,target_is_directory=True)
    (reports/'trace.tsv').write_text('hash\tname\tstatus\texit\nab/123456\tVERIFY_PILOT_MOUNTS\tCOMPLETED\t0\n')
    task_trace(run,'mount-probe',100)


def start(c,root,sheet,name):
    cfg=pc.load_project(root,'analysis',c.here)
    env=pr.runtime_settings(cfg.settings,root,cfg.analysis_files['resources.json'])
    run=launch.create(root,sheet,name=name,alpine=c.here)
    ex.startup(run,c.here)
    return run,dict(env,SLURM_JOB_ID='99')


def execute(c,case,run,env,monkeypatch,reused,pending,*,fail_aggregation=False):
    ex.site_paths(run,c.here,env)
    with (run/"ready-status.json").open("x") as out, contextlib.redirect_stdout(out):
        ar.ready(run,c.here,env)
    mount_probe(run,case.raw)
    (run/'controller.started').touch()
    with (run/imp.LOCK).open('rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert ex.prepare(run,c.here,env,lock.fileno())==len(pending)
        data,rows,_=ex.load(run,c.here)
        assert data['reuse_plan']['reused']==reused
        assert [row['sample'] for row in rows]==pending
        if pending:
            for phase,job in [('preprocessing',110),('analysis',120)]:
                traces=[]
                for sample in pending:
                    fake_phase(case,case.run,run,sample,phase)
                    trace=run/phase/'reports/trace.tsv'; traces.extend(trace.read_text().splitlines()[1:])
                trace.write_text('hash\tname\tstatus\texit\n'+'\n'.join(traces)+'\n')
                task_trace(run,phase,job)
                if phase=='preprocessing': ex.handoff_pending(run,c.here,env)
            merge=run/ex.STAGED/'pending_only_merge.tsv'
            task=next((run/'analysis/work').glob('*/*'))
            shutil.copyfile(merge,task/merge.name)
            for rel in rc.RETAINED_REPORTS:
                dest=run/rel; dest.parent.mkdir(parents=True,exist_ok=True)
                dest.write_text('' if dest.name=='mgx_failed_samples.txt' else 'synthetic workflow report\n')
                if rel not in rc.WORKFLOW_REPORTS: shutil.copyfile(dest,task/dest.name)
            ex.certify(run,c.here,env)
        ex.finish(run,c.here,env)
        ca.prepare(run,c.here,env)
        if fail_aggregation:
            with pytest.raises(ValueError,match='verified complete cohort'):
                rc.automatic(run,c.here,env,inherited_fd=lock.fileno())
            assert not (run/rc.START).exists()
        else:
            with monkeypatch.context() as m:
                m.setattr(ca.qc.subprocess,'run',mock_multiqc)
                m.chdir(run/ca.STAGE); ca.qc_task(run)
            original=ft.build
            with monkeypatch.context() as m:
                m.setattr(ft,'build',lambda r,u,o,**kw:original(r,u,o,mock_humann,**kw))
                work=run/'cohort-functional/work/mock'; work.mkdir(parents=True)
                m.chdir(work); ca.functional_task(run,c.m.release/'references/utility_mapping/data')
                shutil.copytree(work/ca.FUNC,run/ca.STAGE/ca.FUNC)
            for phase,process,folder,job in [('cohort-qc','PREPROCESS_REPORT',ca.QC,140),('cohort-functional','FUNCTIONAL_TABLES',ca.FUNC,141)]:
                record_task(run,phase,process,folder); task_trace(run,phase,job)
            ca.publish(run,c.here,env)
            permanent=inventory(run/'results')
            with monkeypatch.context() as m:
                queue_mock(m,['99|RUNNING\n'])
                receipt=rc.automatic(run,c.here,env,inherited_fd=lock.fileno())
            assert receipt['raw_input_verification']=='passed'
            assert receipt['status']=='cleanup_complete'
            assert all(not (run/path).exists() for path in receipt['removed_roots'])
            expected=set(rc.RETAINED_REPORTS)|{ex.STAGED+'/pending_only_merge.tsv'} if pending else set()
            assert set(receipt.get('retained_publications',{}))==expected
            assert inventory(run/'results')==permanent
            assert ca.verify_final(run)['status']=='complete'
    # Simulate the shell EXIT trap; not real controller execution.
    (run/'controller.exit').write_text('7\n' if fail_aggregation else '0\n')
    with imp.lock(run,False):
        assert rr.audit(run)['state']==('samples_certified_only' if fail_aggregation else 'cohort_verified')


def test_project_isolation_recovery_and_complete_lifecycle(project_pair,monkeypatch):
    c,case,a,b=project_pair
    raw,reference=inventory(case.raw),inventory(c.m.release)
    monkeypatch.setenv('DB_ROOT','/wrong'); monkeypatch.setenv('RUN_ROOT','/wrong')
    first,env=start(c,a,'pilot.csv','pilot')
    execute(c,case,first,env,monkeypatch,[],['pe'])
    old=inventory(first)
    other,env_b=start(c,b,'pilot.csv','isolated')
    execute(c,case,other,env_b,monkeypatch,[],['pe'])
    other_before=inventory(other)
    mixed,env_b=start(c,b,'cohort.csv','mixed-success')
    execute(c,case,mixed,env_b,monkeypatch,['pe'],['se'])
    assert sc.verify(mixed,'pe')==sc.verify(other,'pe')
    assert ca.verify_final(mixed)['sample_order']==['pe','se']
    mixed_before=inventory(mixed)
    resource=a/'config/resources.json'; values=json.loads(resource.read_text())
    values['analysis']['processes']['metaphlan']['cpus']+=1
    db.atomic_json(resource,values)
    failed,env_a=start(c,a,'cohort.csv','mixed')
    (a/'config/site.env').write_text('invalid after submission\n')
    execute(c,case,failed,env_a,monkeypatch,['pe'],['se'],fail_aggregation=True)
    assert sc.verify(failed,'pe')==sc.verify(first,'pe')
    (a/'config/site.env').write_bytes((failed/ar.PROJECT_SITE).read_bytes())
    failed_before=inventory(failed)
    recovered,env_a=start(c,a,'cohort.csv','recover')
    execute(c,case,recovered,env_a,monkeypatch,['pe','se'],[])
    assert ca.verify_final(recovered)['sample_order']==['pe','se']
    for sample in ('pe','se'): assert sc.verify(recovered,sample)==sc.verify(failed,sample)
    assert inventory(first)==old and inventory(other)==other_before
    assert inventory(mixed)==mixed_before
    assert inventory(failed)==failed_before and inventory(case.raw)==raw
    assert inventory(c.m.release)==reference
    assert (c.here/'site.env').read_text()=='invalid legacy config (\n'
