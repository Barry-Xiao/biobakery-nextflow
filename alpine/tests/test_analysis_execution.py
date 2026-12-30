"""009C-2 controller contracts using synthetic files, not real biological tasks."""
import csv
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
from test_sample_reuse import case, inventory
from test_sample_import import paths
import analysis_execution as ex
import analysis_run as ar
import analysis_resources as resources
import database_manager as db
import launcher_preflight as lp
import sample_completion as sc
import sample_identity as si
import sample_import as imp

BASE = Path(__file__).absolute().parents[1]


def new_target(case, names, source_runs=None, completed=('pe',), mode='analysis_test'):
    paths(case, case.run)
    case.snapshot = si.processing_from_snapshot(case.run, case.here)
    for s in completed:
        case.publish(s)
    root = case.base/'runs'; root.mkdir(); (root/'analysis').mkdir()
    source = root/'analysis'/'old'; case.run.rename(source)
    target = root/'analysis'/'new'; target.mkdir()
    for name in ar.snapshot_files('integrated_pilot'):
        shutil.copyfile(source/name, target/name)
    with (target/'samplesheet.csv').open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=si.FIELDS); w.writeheader()
        w.writerows([r for r in case.rows if r['sample'] in names])
    reads, roots = ar.input_paths(target/'samplesheet.csv', str(case.raw), True)
    db.atomic_json(target/'input-paths.json', {'reads':list(map(str,reads)), 'roots':sorted(map(str,roots)), 'reads_root':str(case.raw)})
    resources.snapshot(resources.load(BASE/'tests/fixtures/resources.json'), target, case.here)
    db.atomic_json(target/ar.EXECUTION_OPTIONS, {'source_runs':source_runs})
    identity = db.read_json(source/'run-identity.json')[0]
    identity['mode']=mode; identity['files']={f:db.hash_file(target/f) for f in ar.snapshot_files(mode)}
    db.atomic_json(target/'run-identity.json', identity)
    (target/imp.LOCK).touch(); (target/'provenance').mkdir()
    return root, source, target


def ready_fixture(source, target, monkeypatch):
    # The synthetic completion fixture has no real images or reference release.
    # Only the live site check is mocked; actual identity/certification runs.
    monkeypatch.setattr(ex, 'live', lambda *args: None)
    shutil.copyfile(source/'ready-status.json', target/'ready-status.json')
    for p in (source/'provenance').iterdir():
        shutil.copyfile(p, target/'provenance'/p.name)
    p=target/'mount-probe/reports'; p.mkdir(parents=True)
    db.atomic_json(p/'mount-probe.json', {'status':'passed','work_writable':True})


def fake_phase(case, source, target, sample, phase):
    """Simulate genuine task path layout and trace from the completion fixture."""
    if phase=='preprocessing':
        shutil.copytree(source/sc.qc_path(sample), target/sc.qc_path(sample))
        shutil.copytree(source/'profiling-inputs'/sample, target/'profiling-inputs'/sample)
        names=[f'PREPROCESS_SAMPLE ({sample})']
    else:
        for rel in [*sc.tax_paths(sample).values(), *sc.native_paths(sample).values()]:
            dest=target/ex.STAGED/rel.relative_to('results'); dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source/rel,dest)
        (target/ex.STAGED/'pending_only_merge.tsv').write_text('not a final matrix')
        names=[f'MGX:TAXONOMIC_PROFILING:metaphlan ({sample}:{sc.tax.INDEX})', f'MGX:FUNCTIONAL_PROFILING:humann ({sample})']
    trace=target/phase/'reports/trace.tsv'; trace.parent.mkdir(parents=True,exist_ok=True)
    with (source/phase/'reports/trace.tsv').open() as f:
        rows=list(csv.DictReader(f,delimiter='\t'))
    selected=[r for r in rows if r['name'] in names]
    assert len(selected)==len(names)
    for r in selected:
        old=next((source/phase/'work').glob(r['hash']+'*'))
        dest=target/phase/'work'/old.relative_to(source/phase/'work')
        shutil.copytree(old,dest,symlinks=True)
        command=dest/'.command.sh'; command.write_text(command.read_text().replace(str(case.run),str(target)))
        for link in dest.iterdir():
            if link.is_symlink():
                path=Path(os.readlink(link)); link.unlink(); link.symlink_to(str(path).replace(str(case.run),str(target)))
    with trace.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['hash','name','status','exit'],delimiter='\t'); writer.writeheader(); writer.writerows(selected)


@pytest.mark.parametrize('mode',ar.EXECUTABLE_ANALYSIS)
@pytest.mark.parametrize('source_runs,completed,reused,pending',[(None,('pe',),['pe'],['se']),([],('pe',),[],['pe','se']),(None,('pe','se'),['pe','se'],[])])
def test_execution_partition_and_certification(case,monkeypatch,source_runs,completed,reused,pending,mode):
    root, source, target = new_target(case, ['pe','se'],source_runs,completed,mode)
    assert ex.startup(target,case.here)['mode']==mode
    ready_fixture(source,target,monkeypatch); env={'RUN_ROOT':str(root)}
    before_raw, before_source=inventory(case.raw),inventory(source)
    with (target/imp.LOCK).open('rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert ex.prepare(target,case.here,env,lock.fileno())==len(pending)
        data, rows, _=ex.load(target,case.here)
        assert data['reuse_plan']['reused']==reused
        assert [r['sample'] for r in rows]==pending
        if pending:
            # Combine the two fixture traces when both samples run.
            for phase in ('preprocessing','analysis'):
                traces=[]
                for s in pending:
                    fake_phase(case,source,target,s,phase)
                    p=target/phase/'reports/trace.tsv'
                    traces.extend(p.read_text().splitlines()[1:])
                p.write_text('hash\tname\tstatus\texit\n'+'\n'.join(traces)+'\n')
                if phase=='preprocessing': ex.handoff_pending(target,case.here,env)
            ex.certify(target,case.here,env)
        ex.finish(target,case.here,env)
    status=sc.json_file(target,ex.SUMMARY)
    assert status['sample_order']==['pe','se'] and status['reused']==reused and status['processed']==pending
    assert status['cohort_aggregation']=='not_run'
    assert not (target/'results/pending_only_merge.tsv').exists()
    assert (target/ex.STAGED).exists()==bool(pending)
    assert inventory(case.raw)==before_raw and inventory(source)==before_source
    for s in ['pe','se']: assert sc.verify(target,s)['sample']==s


def test_startup_rejects_link_and_unknown_state(case):
    root, source, target=new_target(case,['pe','se'])
    p=target/imp.LOCK; p.unlink(); p.symlink_to(case.raw/'pe_R1.fq.gz')
    before=inventory(case.raw)
    with pytest.raises((ValueError,db.DatabaseError)): ex.startup(target,case.here)
    assert inventory(case.raw)==before
    p.unlink(); p.touch(); (target/'unexpected').touch()
    with pytest.raises(ValueError,match='Unexpected existing run file'): ex.startup(target,case.here)


def test_startup_refuses_plan_snapshot(case):
    root,source,target=new_target(case,['pe'])
    identity=sc.json_file(target,'run-identity.json'); identity['mode']='analysis_plan'
    identity['files'].pop(ar.EXECUTION_OPTIONS); db.atomic_json(target/'run-identity.json',identity)
    with pytest.raises(ValueError,match='Only executable analysis'): ex.startup(target,case.here)


def test_pending_sheet_tamper_and_changed_raw_stop(case,monkeypatch):
    root,source,target=new_target(case,['pe','se'],[])
    ready_fixture(source,target,monkeypatch)
    with (target/imp.LOCK).open('rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        ex.prepare(target,case.here,{'RUN_ROOT':str(root)},lock.fileno())
        sheet=target/ex.PENDING; content=sheet.read_bytes(); sheet.write_bytes(content+b'\n')
        with pytest.raises(ValueError,match='Pending sheet changed'): ex.load(target,case.here)
        sheet.write_bytes(content)
        # Modify only synthetic test input to exercise failure path.
        path=case.raw/'pe_R1.fq.gz'; path.write_bytes(path.read_bytes()+b'x')
        with pytest.raises(ValueError,match='Input metadata changed'): ex.load(target,case.here)
    assert not (target/ex.SUMMARY).exists() and not (target/sc.ROOT).exists()


def test_invalid_flags_before_host_tools():
    command=['bash',str(BASE/'run.sh'),'--input','fake.csv','--analysis','--resources','fake.json']
    for args in (['--no-reuse','--reuse-from','/fake'],['--plan-only','--execution-test'],['--plan-only','--no-reuse'],['--execution-test','--no-reuse','--reuse-from','/fake']):
        result=subprocess.run(command+args,text=True,capture_output=True)
        assert result.returncode==2 and 'site.env' not in result.stderr


@pytest.mark.parametrize('mode',ar.EXECUTABLE_ANALYSIS)
def test_reuse_options_snapshot_rules(mode):
    assert ar.execution_options(mode)=={'source_runs':None}
    assert ar.execution_options(mode,no_reuse=True)=={'source_runs':[]}
    assert ar.execution_options(mode,['/one','/two'])=={'source_runs':['/one','/two']}
    with pytest.raises(lp.PreflightError): ar.execution_options('analysis_plan',no_reuse=True)
    with pytest.raises(lp.PreflightError): ar.execution_options(mode,['/one'],True)


def test_failed_native_validation_does_not_certify(case,monkeypatch):
    root,source,target=new_target(case,['pe','se'])
    ready_fixture(source,target,monkeypatch)
    env={'RUN_ROOT':str(root)}
    with (target/imp.LOCK).open('rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert ex.prepare(target,case.here,env,lock.fileno())==1
        fake_phase(case,source,target,'se','preprocessing')
        ex.handoff_pending(target,case.here,env)
        fake_phase(case,source,target,'se','analysis')
        bad=target/ex.STAGED/sc.native_paths('se')['genefamilies'].relative_to('results')
        bad.write_text('not the native table\n')
        before=inventory(case.raw)
        with pytest.raises((ValueError,RuntimeError)): ex.certify(target,case.here,env)
        assert inventory(case.raw)==before
        assert sc.verify(target,'pe')['sample']=='pe'
        assert not (target/sc.ROOT/'se'/sc.READY).exists()
        assert not (target/ex.SUMMARY).exists()


@pytest.mark.parametrize("mode",ar.EXECUTABLE_ANALYSIS)
@pytest.mark.parametrize("route",range(5))
def test_controller_shell_routes_and_failure(mode,route):
    # Real launcher/controller shell and run snapshot logic; mock helper actions
    # and Nextflow/Slurm at the process boundary. Biological evidence/import
    # is tested independently above with the real helper implementation.
    from test_analysis_run import PilotTests
    fixture=PilotTests(); fixture.setUp()
    try:
        qc=fixture.base/'qc.sif'; qc.write_bytes(b'qc')
        Path(str(qc)+'.sha256').write_text(hashlib.sha256(b'qc').hexdigest()+'  qc.sif\n')
        fixture.env['PREPROCESS_SIF']=str(qc)
        resource=fixture.base/'resources.json'; shutil.copyfile(BASE/'tests/fixtures/resources.json',resource)
        env,log=fixture.shell_fixture()
        helper=fixture.here/'bin/analysis_execution.py'
        helper.write_text('''import os,sys,shutil,json
from pathlib import Path
a=sys.argv[1]; run=Path(sys.argv[sys.argv.index('--run')+1])
with open(os.environ['MOCK_HELPER_LOG'],'a') as f: f.write(a+'\\n')
if a!='startup': os.fstat(9)
if a=='prepare':
    shutil.copyfile(run/'samplesheet.csv',run/'pending-samplesheet.csv')
    print(os.environ['MOCK_PENDING'])
if a=='handoff': shutil.copyfile(run/'pending-samplesheet.csv',run/'profiling-samplesheet.csv')
if a=='finish': (run/'sample-execution-status.json').write_text('mock certified samples only')
''')
        cohort_helper=fixture.here/'bin/cohort_aggregation.py'
        cohort_helper.write_text('''import os,sys
from pathlib import Path
a=sys.argv[1]; run=Path(sys.argv[sys.argv.index('--run')+1]); os.fstat(9)
with open(os.environ['MOCK_HELPER_LOG'],'a') as f: f.write('cohort-'+a+'\\n')
if a=='prepare': (run/'cohort-staging').mkdir()
if a=='publish': (run/'cohort-staging'/'COHORT_COMPLETE').write_text('mock cohort marker')
''')
        cleanup_helper=fixture.here/'bin/run_cleanup.py'
        cleanup_helper.write_text("""import os,sys
from pathlib import Path
run=Path(sys.argv[sys.argv.index('--run')+1]); os.fstat(9)
assert '--controller-finalize' in sys.argv and not (run/'controller.exit').exists()
assert (run/'cohort-staging'/'COHORT_COMPLETE').is_file()
with open(os.environ['MOCK_HELPER_LOG'],'a') as f: f.write('cleanup-finalize\\n')
if os.environ['MOCK_FAIL_ANALYSIS']=='3': sys.exit(2)
(run/'cleanup-complete.json').write_text('mock cleanup receipt')
""")
        # The existing analysis-run tests cover actual synthetic reference
        # construction/sealing. Here isolate that boundary to test shell routes.
        # The run creation/verification and effective config checks remain real.
        status={'action':'reuse','reference':{'state':'ready',
                'lock_sha256':db.hash_file(fixture.here/'conf/references/v1.yaml'),
                'manifest_sha256':'c'*64},'profile_sif_sha256':db.hash_file(fixture.image),
                'sample_count':1}
        env['MOCK_STATUS']=json.dumps(status)
        preflight=fixture.here/'bin/launcher_preflight.py'
        text=preflight.read_text().replace('    sys.exit(main())',"    print(os.environ['MOCK_STATUS'])")
        preflight.write_text(text)
        run_script=fixture.here/'bin/analysis_run.py'
        stub='''
def ready(run,here,env):
    vals={'BB_RUN_OPTIONS':'--cleanenv --bind /mock:/db:ro',
          'METAPHLAN_DB':'/db/metaphlan','CHOCO_DB':'/db/choco',
          'UNIREF_DB':'/db/uniref','UTILITY_DB':'/db/utility'}
    (run/'binds.env').write_text(''.join(f'export {k}={shlex.quote(v)}\\n' for k,v in vals.items()))
    print(os.environ['MOCK_STATUS'])
'''
        run_script.write_text(run_script.read_text().replace("if __name__=='__main__': sys.exit(main())",stub+"\nif __name__=='__main__': sys.exit(main())"))
        subprocess.run(['git','-C',str(fixture.repo),'add',str(helper),str(cohort_helper),str(cleanup_helper),str(preflight),str(run_script)],check=True)
        subprocess.run(['git','-C',str(fixture.repo),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','mock helper'],check=True)
        nf=fixture.base/'tools/nextflow'; text=nf.read_text()
        text=text.replace("else: raise AssertionError('profiling must not start in integration-only mode')",'''elif flow=='preprocessing.nf':
    assert args[args.index('--sample_only')+1]=='true'
    assert args[args.index('--sheet')+1].endswith('/pending-samplesheet.csv')
    assert args[args.index('-C')+1].endswith('/resources-preprocessing.config')
elif flow=='main.nf':
    assert args[args.index('--samplesheet')+1].endswith('/profiling-samplesheet.csv')
    assert args[args.index('--outdir')+1].endswith('/pending-profiling-results')
    assert args[args.index('-profile')+1]=='alpine_analysis'
    if os.environ['MOCK_FAIL_ANALYSIS']=='1': sys.exit(7)
elif flow=='cohort_qc.nf':
    assert args[args.index('-C')+1].endswith('/resources-preprocessing.config')
    assert args[args.index('--outdir')+1].endswith('/cohort-staging')
elif flow=='cohort_functional.nf':
    assert args[args.index('-C')+1].endswith('/resources-functional_tables.config')
    assert args[args.index('--utility_dir')+1]=='/db/utility'
    assert args[args.index('--outdir')+1].endswith('/cohort-staging')
    if os.environ['MOCK_FAIL_ANALYSIS']=='2': sys.exit(7)
else: raise AssertionError(flow)''')
        nf.write_text(text)
        helper_log=fixture.base/'helper-log'; env['MOCK_HELPER_LOG']=str(helper_log)
        base=['bash',str(fixture.here/'run.sh'),'--input',str(fixture.sheet),'--analysis',*(['--execution-test'] if mode=='analysis_test' else []),'--reads-root',str(fixture.raw),'--resources',str(resource)]
        marker='ANALYSIS_EXECUTION_TEST' if mode=='analysis_test' else 'ANALYSIS'
        for i,(count,fail,flags) in enumerate([('0','0',[]),('1','0',['--no-reuse']),('1','1',['--reuse-from',str(fixture.base/'explicit')]),('0','2',[]),('0','3',[])]):
            if i != route: continue
            env.update(MOCK_PENDING=count,MOCK_FAIL_ANALYSIS=fail)
            helper_log.write_text(''); log.write_text('')
            out=subprocess.run(base+flags+['--run-name',f'test{i}'],env=env,text=True,capture_output=True,timeout=180)
            assert (out.returncode==0)==(fail=='0'),out.stdout+'\n'+out.stderr
            assert (f'{marker}_SAMPLES_PASSED' in out.stdout)==(fail!='1')
            assert (f'{marker}_COHORT_PASSED' in out.stdout)==(fail in ('0','3'))
            assert (f'{marker}_CLEANUP_PASSED' in out.stdout)==(fail=='0')
            run=next((Path(fixture.env['RUN_ROOT'])/'analysis').glob(f'test{i}_*'))
            assert sc.json_file(run,'run-identity.json')['mode']==mode
            assert sc.json_file(run,ar.EXECUTION_OPTIONS)=={'source_runs':[] if i==1 else [str(fixture.base/'explicit')] if i==2 else None}
            expected=['startup','site-check','prepare']
            if count=='1': expected+=['check','handoff']+(['certify'] if fail=='0' else [])
            if fail!='1': expected+=['finish','cohort-prepare']
            if fail in ('0','3'): expected+=['cohort-publish','cleanup-finalize']
            assert helper_log.read_text().splitlines()==expected
            phases=log.read_text().splitlines()
            if fail!='1': assert phases[-2:]==['cohort_qc.nf','cohort_functional.nf']
            else: assert phases[-1:]==['main.nf']
            assert ('preprocessing.nf' in phases)==(count=='1')
            assert (run/ex.SUMMARY).exists()==(fail!='1')
            assert (run/'cohort-staging'/'COHORT_COMPLETE').exists()==(fail in ('0','3'))
            assert (run/'cleanup-complete.json').exists()==(fail=='0')
            assert (run/'controller.exit').read_text().strip()=={'0':'0','1':'7','2':'7','3':'2'}[fail]
    finally:
        fixture.doCleanups()
