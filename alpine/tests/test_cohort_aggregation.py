"""009C-3 synthetic certified-cohort integration; no real MultiQC/HUMAnN binaries."""
import csv
import fcntl
from pathlib import Path
import shutil

import pytest
from test_sample_reuse import case, inventory
from test_analysis_execution import new_target, ready_fixture, fake_phase
import analysis_execution as ex
import cohort_aggregation as ca
import database_manager as db
import functional_tables as ft
import sample_completion as sc
import sample_import as imp
import sample_identity as si
import analysis_run as ar


def complete_accounting(case,names):
    # Add genuine report schema fields to the small 009B fixtures BEFORE
    # certification; update their synthetic task and handoff evidence too.
    for s in names:
        path=case.run/sc.qc_path(s)/'read_accounting.json'
        a=db.read_json(path)[0]; counts=a['repeat_screen']['retained']
        a.update(after_fastp=counts,host_screen={'removed':{},'partner_removed':0},
                 human_direct_hits=0,phix_direct_hits=0,retention_percent=100*a['clean_reads']/a['raw_reads'],
                 direct_human_percent_of_raw=0,mean_clean_length=100,seconds={'host':1,'trf':1,'total':3})
        a['repeat_screen'].update(direct={},partner_removed=0)
        db.atomic_json(path,a)
        shutil.copyfile(path,case.dirs[s][0]/s/'read_accounting.json')
        h=case.run/'profiling-inputs'/s/'handoff.json'; record=db.read_json(h)[0]
        record['accounting_sha256']=db.hash_file(path); db.atomic_json(h,record)


def certify_cohort(case,monkeypatch,reuse='all',names=('pe','se'),mode='analysis_test'):
    for s in names:
        if s not in case.dirs: case.add_sample(s, s.startswith('p'))
    with (case.run/'samplesheet.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=si.FIELDS); w.writeheader(); w.writerows(case.rows)
    case.records=si.collect_inputs(case.run/'samplesheet.csv',case.raw)
    complete_accounting(case,names)
    # Small sealed mapping fixture, not actual HUMAnN data.
    utility=case.base/'utility/data'; utility.mkdir(parents=True)
    records={}
    for name in ('map_ko_uniref90.txt.gz','map_level4ec_uniref90.txt.gz'):
        p=utility/name; p.write_text('mock mapping')
        records['data/'+name]={'size':p.stat().st_size,'sha256':db.hash_file(p)}
    db.atomic_json(utility.parent/db.RECEIPT,{'files':records})
    provenance=case.run/'provenance'; manifest=db.read_json(provenance/'database-manifest.json')[0]
    manifest['components']={'utility_mapping':db.hash_file(utility.parent/db.RECEIPT)}
    db.atomic_json(provenance/'database-manifest.json',manifest)
    for p in (provenance/'reference-status.json',case.run/'ready-status.json',case.run/'initial-status.json'):
        obj=db.read_json(p)[0]; ref=obj if p.name=='reference-status.json' else obj['reference']
        ref['manifest_sha256']=db.hash_file(provenance/'database-manifest.json'); db.atomic_json(p,obj)
    identity=db.read_json(case.run/'run-identity.json')[0]
    identity['files']={name:db.hash_file(case.run/name) for name in ar.snapshot_files('integrated_pilot')}
    db.atomic_json(case.run/'run-identity.json',identity)
    root, source, run=new_target(case,list(names), [] if reuse=='none' else None,
        names if reuse=='all' else (names[0],),mode=mode)
    ready_fixture(source,run,monkeypatch); env={'RUN_ROOT':str(root)}
    with (run/imp.LOCK).open('rb+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        ex.prepare(run,case.here,env,lock.fileno())
        _,pending,_=ex.load(run,case.here)
        if pending:
            for phase in ('preprocessing','analysis'):
                traces=[]
                for row in pending:
                    fake_phase(case,source,run,row['sample'],phase)
                    p=run/phase/'reports/trace.tsv'; traces.extend(p.read_text().splitlines()[1:])
                p.write_text('hash\tname\tstatus\texit\n'+'\n'.join(traces)+'\n')
                if phase=='preprocessing': ex.handoff_pending(run,case.here,env)
            ex.certify(run,case.here,env)
        ex.finish(run,case.here,env)
    return run,source,utility,env


def mock_multiqc(args,**kwargs):
    out=Path(args[args.index('--outdir')+1]); inputs=[Path(p) for p in args[args.index('--outdir')+2:]]
    assert all(p.is_file() and (p.name.endswith('_fastp.json') or p.name.endswith('_fastqc.zip')) for p in inputs)
    data=out/'multiqc_data'; data.mkdir(); (out/'multiqc_report.html').write_text('<html>synthetic</html>')
    ledger=['Module\tSection\tSample Name\tSource']; modules={'fastqc':[],'fastp':[]}
    for p in inputs:
        mod='fastp' if p.name.endswith('_fastp.json') else 'fastqc'; name=p.name
        modules[mod].append(name); ledger.append(f'{mod}\tall\t{name}\t{p}')
    (data/'multiqc_sources.txt').write_text('\n'.join(ledger)+'\n')
    for mod, names in modules.items():
        (data/f'multiqc_{mod}.txt').write_text('Sample\tvalue\n'+'\n'.join(f'{n}\t1' for n in names)+'\n')


def mock_humann(args):
    src=Path(args[args.index('--input')+1]); out=Path(args[args.index('--output')+1]); lines=src.read_text().splitlines()
    if args[0]=='humann_regroup_table': out.write_text(src.read_text())
    else:
        rows=[line.split('\t') for line in lines[1:]]; denom=sum(float(v) for k,v in rows if '|' not in k)
        out.write_text(lines[0]+'\n'+'\n'.join(f'{k}\t{float(v)/denom*1e6:.6g}' for k,v in rows)+'\n')


def record_task(run,phase,name,folder):
    task=run/phase/'work/ab/123456abcdef'; task.mkdir(parents=True)
    shutil.copytree(run/ca.STAGE/folder,task/folder)
    (task/'.command.sh').write_text('synthetic aggregation command\n')
    trace=run/phase/'reports/trace.tsv'; trace.parent.mkdir(parents=True)
    trace.write_text(f'hash\tname\tstatus\texit\nab/123456\t{name}\tCOMPLETED\t0\n')


def aggregate(case,monkeypatch,reuse='all',publish=True,names=('pe','se'),mode='analysis_test'):
    run,source,utility,env=certify_cohort(case,monkeypatch,reuse,names,mode)
    before_raw=inventory(case.raw); before_source=inventory(source)
    summary=sc.json_file(run,ex.SUMMARY)
    # Simulate missing historical task caches. Delete synthetic only.
    for name in ('analysis','preprocessing','profiling-inputs',ex.STAGED):
        if (run/name).exists(): shutil.rmtree(run/name)
    with imp.lock(run,True): ca.prepare(run,case.here,env)
    (run/sc.qc_path('pe')/'reports'/'extra_fastp.json').write_text('not certified')
    with monkeypatch.context() as m:
        m.setattr(ca.qc.subprocess,'run',mock_multiqc)
        m.chdir(run/ca.STAGE); ca.qc_task(run)
    original=ft.build
    with monkeypatch.context() as m:
        m.setattr(ft,'build',lambda r,u,o,**kw:original(r,u,o,mock_humann,**kw))
        work=run/'cohort-functional/work/mock'; work.mkdir(parents=True)
        m.chdir(work); ca.functional_task(run,utility)
        shutil.copytree(work/ca.FUNC,run/ca.STAGE/ca.FUNC)
    record_task(run,'cohort-qc','PREPROCESS_REPORT',ca.QC)
    record_task(run,'cohort-functional','FUNCTIONAL_TABLES',ca.FUNC)
    if publish:
        with imp.lock(run,True): ca.publish(run,case.here,env)
        assert ca.verify_final(run)['sample_order']==summary['sample_order']
    assert inventory(case.raw)==before_raw and inventory(source)==before_source
    return run,env,summary


@pytest.mark.parametrize('reuse,counts',[('all',(2,0)),('mixed',(1,1)),('none',(0,2))])
def test_complete_cohort(case,monkeypatch,reuse,counts):
    run,env,summary=aggregate(case,monkeypatch,reuse)
    assert (len(summary['reused']),len(summary['processed']))==counts
    final=run/ca.FINAL
    assert (final/ca.READY).is_file() and not (run/ca.STAGE).exists()
    for name in ('genefamilies.native.tsv','ko.cpm.tsv','ec.cpm.tsv','reactions.cpm.tsv','pathcoverage.native.tsv'):
        assert (final/ca.FUNC/'merged'/name).read_text().splitlines()[0]=='feature\tpe\tse'
    assert (final/ca.TAX/'humann_compatible_relative_abundance.tsv').read_text().splitlines()[0]=='clade_name\tpe\tse'
    assert not (final/ca.FUNC/'per_sample').exists()
    with imp.lock(run,True),pytest.raises(ValueError,match='destination already exists'): ca.prepare(run,case.here,env)


def test_publish_rejects_wrong_sample_order(case,monkeypatch):
    run,env,_=aggregate(case,monkeypatch,publish=False)
    p=run/ca.STAGE/ca.TAX/'all_taxa/relative_abundance.tsv'
    p.write_text(p.read_text().replace('clade_name\tpe\tse','clade_name\tse\tpe'))
    with imp.lock(run,True),pytest.raises(ValueError,match='Wrong cohort columns'): ca.publish(run,case.here,env)
    assert not (run/ca.FINAL).exists()


def test_published_corruption_detected(case,monkeypatch):
    run,_,_=aggregate(case,monkeypatch)
    p=run/ca.FINAL/ca.FUNC/'merged/ko.cpm.tsv'; p.write_bytes(p.read_bytes()+b'\n')
    with pytest.raises(ValueError,match='integrity mismatch'): ca.verify_final(run)


def test_multiqc_collision_rejected(case,monkeypatch):
    run,_,summary=aggregate(case,monkeypatch,publish=False)
    folder=run/ca.STAGE/ca.QC; sources=folder/'multiqc_data/multiqc_sources.txt'
    rows=sources.read_text().splitlines(); sources.write_text('\n'.join(rows[:-1])+'\n')
    with pytest.raises(ValueError,match='sources incomplete'): ca.validate_multiqc(folder,ca.qc_inputs(run,ca.certificates(run,summary)))


def test_plan_change_stops_tasks(case,monkeypatch):
    run,source,utility,env=certify_cohort(case,monkeypatch)
    with imp.lock(run,True): ca.prepare(run,case.here,env)
    p=run/ca.STAGE/ca.PLAN; obj=db.read_json(p)[0]; obj['sample_order'].reverse(); db.atomic_json(p,obj)
    with pytest.raises(ValueError,match='plan changed'): ca.task_inputs(run)


def test_more_than_three_samples_and_requested_order(case,monkeypatch):
    run,_,summary=aggregate(case,monkeypatch,names=('pe','se','p2','s2'))
    assert summary['sample_order']==['pe','se','p2','s2']
    path=run/ca.FINAL/ca.FUNC/'merged/genefamilies.native.tsv'
    assert path.read_text().splitlines()[0]=='feature\tpe\tse\tp2\ts2'


def test_changed_mapping_stops_functional_task(case,monkeypatch):
    run,source,utility,env=certify_cohort(case,monkeypatch)
    with imp.lock(run,True): ca.prepare(run,case.here,env)
    (utility/'map_ko_uniref90.txt.gz').write_text('MOCK mapping') # same size
    with pytest.raises(ValueError,match='Locked utility mapping changed'): ca.locked_mapping_hashes(run,utility)


def test_corrupted_native_input_prevents_preparation(case,monkeypatch):
    run,source,utility,env=certify_cohort(case,monkeypatch)
    p=run/sc.native_paths('pe')['genefamilies']; p.write_bytes(p.read_bytes()+b'\n')
    with imp.lock(run,True),pytest.raises(ValueError,match='Output integrity mismatch'): ca.prepare(run,case.here,env)
    assert not (run/ca.STAGE).exists()


def test_task_publication_mismatch_prevents_marker(case,monkeypatch):
    run,env,_=aggregate(case,monkeypatch,publish=False)
    p=run/ca.STAGE/ca.QC/'README.txt'; p.write_text('different task output')
    with imp.lock(run,True),pytest.raises(ValueError,match='Published cohort outputs differ'): ca.publish(run,case.here,env)
    assert not (run/ca.FINAL).exists()


def test_missing_aggregation_phase_prevents_marker(case,monkeypatch):
    run,env,_=aggregate(case,monkeypatch,publish=False)
    shutil.rmtree(run/ca.STAGE/ca.FUNC) # synthetic only
    with imp.lock(run,True),pytest.raises(ValueError,match='Unexpected cohort staging'): ca.publish(run,case.here,env)
    assert not (run/ca.FINAL).exists()


def test_production_five_sample_cohort(case,monkeypatch):
    names=('pe','se','p2','s2','p3')
    run,_,summary=aggregate(case,monkeypatch,reuse='none',names=names,mode='analysis')
    assert summary['processed']==list(names) and not summary['reused']
    assert ca.verify_final(run)['sample_order']==list(names)
    assert sc.json_file(run,'run-identity.json')['mode']=='analysis'
    assert (run/ca.FINAL/ca.FUNC/'merged/ko.cpm.tsv').read_text().splitlines()[0]=='feature\t'+'\t'.join(names)
