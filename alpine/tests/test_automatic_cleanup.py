"""Locked controller cleanup and new-run recovery with synthetic data only."""
import fcntl
import os
import shutil
import subprocess

import pytest
from test_run_retention import managed_fixture
from test_sample_reuse import case, inventory
import test_cohort_aggregation as fixture
import test_analysis_execution as execution_fixture
import analysis_execution as ex
import analysis_run as ar
import cohort_aggregation as ca
import database_manager as db
import run_cleanup as rc
import run_retention as rr
import sample_completion as sc
import sample_import as imp


def finalizing(case, monkeypatch, mode='analysis_test'):
    # Record scheduler IDs BEFORE the cohort certificate binds the trace rows.
    record = fixture.record_task
    def native_record(run,phase,name,folder):
        record(run,phase,name,folder)
        trace=run/phase/'reports/trace.tsv'
        lines=trace.read_text().splitlines()
        jid={'cohort-qc':'101','cohort-functional':'102'}[phase]
        trace.write_text(lines[0]+'\tnative_id\n'+lines[1]+'\t'+jid+'\n')
        (run/phase/'work/ab/123456abcdef/.exitcode').write_text('0\n')
    monkeypatch.setattr(fixture,'record_task',native_record)
    run,_,_=fixture.aggregate(case,monkeypatch,mode=mode)
    task=run/'mount-probe/work/ab/123456abcdef'; task.mkdir(parents=True)
    (task/'.exitcode').write_text('0\n'); (task/'.command.sh').write_text('synthetic probe\n')
    (task/'raw-link').symlink_to(case.raw,target_is_directory=True)
    (run/'mount-probe/reports/trace.tsv').write_text('hash\tname\tstatus\texit\tnative_id\nab/123456\tVERIFY_PILOT_MOUNTS\tCOMPLETED\t0\t100\n')
    (run/'controller.started').touch()
    return run


def queue_mock(monkeypatch, answer):
    original=subprocess.run
    def run(args,*a,**kw):
        if args[0]=='squeue':
            assert args==['squeue','--noheader','--all','--local','--states=all',f'--user={os.geteuid()}','--format=%i|%T']
            assert not any(k.startswith('SQUEUE_') for k in kw['env'])
            assert kw['check'] and kw['timeout']==30
            if isinstance(answer[0], Exception): raise answer[0]
            return subprocess.CompletedProcess(args,0,answer[0],'')
        return original(args,*a,**kw)
    monkeypatch.setattr(rc.subprocess,'run',run)


@pytest.mark.parametrize('mode',ar.EXECUTABLE_ANALYSIS)
def test_automatic_cleanup_and_safety(managed_fixture,monkeypatch,mode):
    c=managed_fixture; run=finalizing(c,monkeypatch,mode)
    before=inventory(c.raw); permanent=inventory(run/'results'); source=inventory(run.parent/'old')
    env={'SLURM_JOB_ID':'99'}
    answer=['99|RUNNING\n101|SUSPENDED\n']; queue_mock(monkeypatch,answer)
    # Outside the live controller, manual audit still requires its real exit.
    with imp.lock(run,False):
        assert rr.audit(run)['state']=='cohort_verified_exit_unconfirmed'
        with pytest.raises(ValueError,match='verified complete cohort'): rc.prepare(run)
    all_before=inventory(run)
    with (run/imp.LOCK).open('rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(ValueError,match='Child jobs still active'): rc.automatic(run,c.here,env,inherited_fd=lock.fileno())
        assert inventory(run)==all_before
        answer[0]=subprocess.TimeoutExpired('squeue',30)
        with pytest.raises(subprocess.TimeoutExpired): rc.automatic(run,c.here,env,inherited_fd=lock.fileno())
        assert inventory(run)==all_before
        answer[0]='12345|RUNNING\n'
        with pytest.raises(ValueError,match='controller not found'): rc.automatic(run,c.here,env,inherited_fd=lock.fileno())
        assert inventory(run)==all_before
        answer[0]='99|RUNNING\n101|COMPLETED\n12345_1|PENDING\n'
        receipt=rc.automatic(run,c.here,env,inherited_fd=lock.fileno())
        assert receipt['automatic_controller']['child_job_ids']==['100','101','102']
        assert receipt['automatic_controller']['child_states']=={'100':[],'101':['COMPLETED'],'102':[]}
        assert receipt['raw_input_verification']=='passed'
        assert receipt['status']=='cleanup_complete'
        assert not (run/'controller.exit').exists()  # only shell writes real exit
        with pytest.raises(ValueError,match='active controller'):
            with imp.lock(run,False): pass
    assert inventory(c.raw)==before and inventory(run/'results')==permanent and inventory(run.parent/'old')==source
    assert ca.verify_final(run)['status']=='complete'
    assert all(not (run/p).exists() for p in receipt['removed_roots'])
    (run/'controller.exit').write_text('0\n')  # simulate actual shell EXIT trap
    with imp.lock(run,False): assert rr.audit(run)['state']=='cohort_verified'
    with pytest.raises(ValueError,match='already recorded'):
        with (run/imp.LOCK).open('rb+') as lock: rc.automatic(run,c.here,env,inherited_fd=lock.fileno())


def test_scheduler_trace_rejects_missing_and_failed(managed_fixture,monkeypatch):
    c=managed_fixture; run=finalizing(c,monkeypatch); manifest=ca.verify_final(run)
    trace=run/'mount-probe/reports/trace.tsv'; text=trace.read_text()
    for changed,match in [(text.replace('native_id','unknown'),'Missing scheduler trace fields'),
                          (text.replace('COMPLETED','FAILED'),'Unsuccessful scheduler trace'),
                          (text.replace('\t100\n','\t99\n'),'Invalid/duplicate child job ID'),
                          (text.replace('\t100\n','\t101\n'),'Invalid/duplicate child job ID')]:
        trace.write_text(changed)
        with pytest.raises(ValueError,match=match): rc.scheduler_evidence(run,manifest,{'SLURM_JOB_ID':'99'})
    assert not (run/rc.START).exists()
    assert (run/'mount-probe/work/ab/123456abcdef').is_dir()


def test_automatic_rejects_missing_cohort(managed_fixture,monkeypatch):
    c=managed_fixture; run,_,_,_=fixture.certify_cohort(c,monkeypatch,reuse='mixed')
    (run/'controller.started').touch()
    before=inventory(run)
    with (run/imp.LOCK).open('rb+') as lock:
        with pytest.raises(ValueError,match='verified complete cohort'): rc.automatic(run,c.here,{'SLURM_JOB_ID':'99'},inherited_fd=lock.fileno())
    assert inventory(run)==before


def recovery_target(c,failed):
    target=failed.parent/'recovery'; target.mkdir()
    identity=db.read_json(failed/'run-identity.json')[0]
    for name in ar.snapshot_files(identity['mode']):
        shutil.copyfile(failed/name,target/name)
    db.atomic_json(target/ar.EXECUTION_OPTIONS,{'source_runs':[str(failed)]})
    identity['files']={name:db.hash_file(target/name) for name in ar.snapshot_files(identity['mode'])}
    db.atomic_json(target/'run-identity.json',identity)
    (target/imp.LOCK).touch(); (target/'provenance').mkdir()
    return target


@pytest.mark.parametrize('all_certified',[False,True])
def test_failed_run_new_run_recovery(managed_fixture,monkeypatch,all_certified):
    c=managed_fixture
    if all_certified:
        failed,_,_,_=fixture.certify_cohort(c,monkeypatch,reuse='mixed')
        expected=['pe','se']
    else:
        root,source,failed=fixture.new_target(c,['pe','se'],None,('pe',))
        execution_fixture.ready_fixture(source,failed,monkeypatch)
        with (failed/imp.LOCK).open('rb+') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            assert ex.prepare(failed,c.here,{'RUN_ROOT':str(root)},lock.fileno())==1
        expected=['pe']
    (failed/'controller.started').touch(); (failed/'controller.exit').write_text('7\n')
    evidence=failed/'failure-evidence.txt'; evidence.write_text('synthetic failure\n')
    before=inventory(failed); raw=inventory(c.raw)
    target=recovery_target(c,failed)
    execution_fixture.ready_fixture(failed,target,monkeypatch)
    with (target/imp.LOCK).open('rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert ex.prepare(target,c.here,{'RUN_ROOT':str(failed.parent.parent)},lock.fileno())==2-len(expected)
    plan=sc.json_file(target,ex.PLAN)['reuse_plan']
    assert plan['reused']==expected and plan['pending']==([] if all_certified else ['se'])
    for sample in expected:
        assert sc.verify(target,sample)==sc.verify(failed,sample)
    assert inventory(failed)==before and inventory(c.raw)==raw
    assert evidence.is_file() and not (failed/rc.START).exists()


def test_automatic_interruption_no_retry(managed_fixture,monkeypatch):
    c=managed_fixture; run=finalizing(c,monkeypatch)
    queue_mock(monkeypatch,['99|RUNNING\n'])
    before=inventory(c.raw); permanent=inventory(run/'results'); original=rc.erase
    def interrupted(run,rel,records,inode):
        if rel.startswith('cohort-qc'): raise OSError('synthetic interruption')
        original(run,rel,records,inode)
    monkeypatch.setattr(rc,'erase',interrupted)
    with (run/imp.LOCK).open('rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(OSError,match='synthetic interruption'):
            rc.automatic(run,c.here,{'SLURM_JOB_ID':'99'},inherited_fd=lock.fileno())
        assert (run/rc.START).is_file() and not (run/rc.DONE).exists()
        with pytest.raises(ValueError,match='already started'):
            rc.automatic(run,c.here,{'SLURM_JOB_ID':'99'},inherited_fd=lock.fileno())
    assert inventory(c.raw)==before and inventory(run/'results')==permanent
    assert ca.verify_final(run)['status']=='complete'


def test_scheduler_waits_for_completing_child(managed_fixture,monkeypatch):
    c=managed_fixture; run=finalizing(c,monkeypatch)
    answer=['99|RUNNING\n101|COMPLETING\n']; queue_mock(monkeypatch,answer)
    delays=[]
    def drained(seconds):
        delays.append(seconds); answer[0]='99|RUNNING\n101|COMPLETED\n'
    monkeypatch.setattr(rc.time,'sleep',drained)
    receipt=rc.scheduler_evidence(run,ca.verify_final(run),{'SLURM_JOB_ID':'99'})
    assert delays==[5] and receipt['child_states']['101']==['COMPLETED']
    assert not (run/rc.START).exists()


def test_scheduler_covers_mixed_and_reference_phases(case,monkeypatch):
    run=case.base/'scheduler'; run.mkdir()
    phases=('mount-probe','cohort-qc','cohort-functional','preprocessing','analysis','acquisition','construction')
    for i,phase in enumerate(phases,100):
        folder=run/phase/'reports'; folder.mkdir(parents=True)
        (folder/'trace.tsv').write_text(f'hash\tstatus\texit\tnative_id\nab/123456\tCOMPLETED\t0\t{i}\n')
    answer=['99|RUNNING\n104|RUNNING\n']; queue_mock(monkeypatch,answer)
    with pytest.raises(ValueError,match='104'):
        rc.scheduler_evidence(run,{'processed':['pe']},{'SLURM_JOB_ID':'99'})
    answer[0]='99|RUNNING\n'
    report=rc.scheduler_evidence(run,{'processed':['pe']},{'SLURM_JOB_ID':'99'})
    assert set(report['trace_sha256'])==set(phases)
    assert report['child_job_ids']==[str(i) for i in range(100,107)]


def test_cleaned_production_run_can_be_reused(managed_fixture,monkeypatch):
    c=managed_fixture; old=finalizing(c,monkeypatch,mode='analysis')
    queue_mock(monkeypatch,['99|RUNNING\n'])
    with (old/imp.LOCK).open('rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        rc.automatic(old,c.here,{'SLURM_JOB_ID':'99'},inherited_fd=lock.fileno())
    (old/'controller.exit').write_text('0\n')
    before=inventory(old); raw=inventory(c.raw)
    target=recovery_target(c,old)
    execution_fixture.ready_fixture(old,target,monkeypatch)
    with (target/imp.LOCK).open('rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert ex.prepare(target,c.here,{'RUN_ROOT':str(old.parent.parent)},lock.fileno())==0
        ex.finish(target,c.here,{'RUN_ROOT':str(old.parent.parent)})
    assert sc.json_file(target,ex.SUMMARY)['reused']==['pe','se']
    assert inventory(old)==before and inventory(c.raw)==raw
