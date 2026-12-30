"""Synthetic cleanup safety; never point at real sequencing data."""
import os
from pathlib import Path
import shutil
import pytest

from test_run_retention import managed_fixture, complete
from test_sample_reuse import case, inventory
import test_cohort_aggregation as fixture
import run_cleanup as rc
import run_retention as rr
import cohort_aggregation as ca
import sample_completion as sc
import sample_import as imp


def finished(case, monkeypatch):
    run = complete(case, monkeypatch)
    for phase in ('cohort-qc','cohort-functional'):
        task = run/phase/'work/ab/123456abcdef'
        (task/'.exitcode').write_text('0\n')
    return run


def plan(run):
    with imp.lock(run,False):
        return rc.prepare(run)[0]


def test_review_apply_and_independent_reuse(managed_fixture,monkeypatch):
    c=managed_fixture; run=finished(c,monkeypatch)
    work=run/'cohort-qc/work/ab/123456abcdef'
    raw=next(c.raw.glob('*.fq.gz'))
    (work/'raw-link').symlink_to(raw)
    (work/'dir-link').symlink_to(c.raw, target_is_directory=True)
    (work/'dangling').symlink_to('/nonexistent')
    before=inventory(c.raw); permanent=inventory(run/'results'); source=inventory(run.parent/'old')
    untraced=run/'cohort-qc/work/ab/abcdef123456'; untraced.mkdir(); (untraced/'keep').write_text('keep')
    all_before=inventory(c.base)
    p=plan(run)
    assert inventory(c.base)==all_before
    assert len(p['roots'])==2 and str(untraced.relative_to(run)) in p['retained_untraced_entries']
    with pytest.raises(ValueError,match='confirmation'):
        rc.apply(run,p['plan_sha256'])
    assert inventory(c.base)==all_before
    report=rc.apply(run,p['plan_sha256'],jobs_stopped=True)
    assert report['status']=='cleanup_complete' and not work.exists()
    assert (untraced/'keep').read_text()=='keep'
    assert inventory(c.raw)==before and inventory(run/'results')==permanent and inventory(run.parent/'old')==source
    assert ca.verify_final(run)['sample_order']==['pe','se']
    assert (run/rc.START).is_file() and (run/rc.DONE).is_file()
    assert sc.verify(run,'pe')['sample']=='pe'
    with pytest.raises(ValueError,match='already started'): plan(run)


def test_changed_plan_no_deletion(managed_fixture,monkeypatch):
    run=finished(managed_fixture,monkeypatch); p=plan(run)
    (run/'cohort-qc/work/ab/123456abcdef/added').write_text('unexpected')
    before=inventory(run)
    with pytest.raises(ValueError,match='plan changed'): rc.apply(run,p['plan_sha256'],jobs_stopped=True)
    assert inventory(run)==before and not (run/rc.START).exists()


def test_hardlink_mount_and_failed_trace(managed_fixture,monkeypatch):
    c=managed_fixture; run=finished(c,monkeypatch); task=run/'cohort-qc/work/ab/123456abcdef'
    raw=next(c.raw.glob('*.fq.gz')); link=task/'hardlink'; os.link(raw,link)
    with pytest.raises(ValueError,match='Unsafe/unverified'): plan(run)
    assert link.samefile(raw) and raw.stat().st_nlink==2
    link.unlink() # synthetic test link only
    real=rr.mount_points
    with monkeypatch.context() as m:
        m.setattr(rr,'mount_points',lambda:real()|{task.resolve()})
        with pytest.raises(ValueError,match='Unsafe/unverified'): plan(run)
    (task/'.exitcode').write_text('1\n')
    with pytest.raises(ValueError,match='Unconfirmed task exit'): plan(run)
    assert task.exists() and not (run/rc.START).exists()


def test_sample_only_and_active_controller(managed_fixture,monkeypatch):
    run,_,_,_=fixture.certify_cohort(managed_fixture,monkeypatch,reuse='mixed')
    (run/'controller.exit').write_text('0\n')
    before=inventory(run)
    with pytest.raises(ValueError,match='verified complete cohort'): plan(run)
    with imp.lock(run,True),pytest.raises(ValueError,match='active controller'): plan(run)
    assert inventory(run)==before


def test_partial_cleanup_no_retry(managed_fixture,monkeypatch):
    run=finished(managed_fixture,monkeypatch); p=plan(run); old=rc.erase
    def fail(run,rel,records,inode):
        if rel.startswith('cohort-qc'): raise OSError('synthetic interruption')
        old(run,rel,records,inode)
    monkeypatch.setattr(rc,'erase',fail)
    with pytest.raises(OSError,match='interruption'): rc.apply(run,p['plan_sha256'],jobs_stopped=True)
    assert (run/rc.START).is_file() and not (run/rc.DONE).exists()
    assert ca.verify_final(run)['status']=='complete'
    with pytest.raises(ValueError,match='already started'): plan(run)


@pytest.mark.parametrize("with_reports", [False, True])
def test_staged_and_handoff_ownership(managed_fixture,monkeypatch,with_reports):
    # Use a genuinely certified processed sample and reconstruct the synthetic
    # handoff/publication trees removed by the cohort fixture. The fixture's
    # fake pending merge has no matching task output: reject it.
    import analysis_execution as ex
    import test_analysis_execution as ef
    c=managed_fixture; run,_,summary=fixture.aggregate(c,monkeypatch,reuse='mixed')
    (run/'controller.exit').write_text('0\n')
    for phase in ('cohort-qc','cohort-functional'):
        (run/phase/'work/ab/123456abcdef/.exitcode').write_text('0\n')
    source=run.parent/'old'; sample=summary['processed'][0]
    for phase in ('preprocessing','analysis'):
        ef.fake_phase(c,source,run,sample,phase) if phase=='analysis' else None
    # Copy existing synthetic preprocessing task and handoff without modifying
    # already certified permanent output.
    shutil.copytree(source/'profiling-inputs'/sample,run/'profiling-inputs'/sample)
    for phase in ('analysis',):
        for p in (run/phase/'work').glob('*/*'):
            (p/'.exitcode').write_text('0\n')
    with pytest.raises(ValueError,match='Unrecognized pending publication'): plan(run)
    # Only remove the synthetic unmatched file from the fixture.
    (run/ex.STAGED/'pending_only_merge.tsv').unlink()
    retained = {}
    if with_reports:
        stage=run/ex.STAGED
        reports = {
            'input_check/mgx_failed_samples.txt':'',
            'input_check/mgx_input_check.tsv':'sample\tfile\tstatus\treads\tproblem\n'+sample+'\t'+sample+'.profiling.fastq.gz\tPASS\t2\t\n',
            'pipeline_info/software_versions.tsv':'tool\tversion\tsteps\nhumann\t3.9\thumann\nmetaphlan\t4.1.1 (11 Mar 2024)\tmetaphlan\n',
            'pipeline_info/pipeline_log.txt':'synthetic pipeline log\n',
        }
        for rel,text in reports.items():
            dest=stage/rel; dest.parent.mkdir(exist_ok=True); dest.write_text(text)
            retained[str(dest.relative_to(run))]=sc.file_record(dest)
        task=next((run/'analysis/work').glob('*/*'))
        (task/'pipeline_log.txt').write_text(reports['pipeline_info/pipeline_log.txt'])
        # A direct file publication with a valid source is preserved too.
        (task/'direct.tsv').write_text('verified publication\n')
        (stage/'direct.tsv').write_text('verified publication\n')
        retained[f'{ex.STAGED}/direct.tsv']=sc.file_record(stage/'direct.tsv')
        unknown=stage/'input_check/unknown.tsv'; unknown.write_text('unknown')
        with pytest.raises(ValueError,match='Unrecognized pending workflow report'): plan(run)
        unknown.unlink()
        failed=stage/'input_check/mgx_failed_samples.txt'; failed.write_text(sample+'\n')
        with pytest.raises(ValueError,match='Nonempty failed-sample'): plan(run)
        failed.write_text('')
        report=stage/'pipeline_info/pipeline_log.txt'; report.write_text('different bytes')
        with pytest.raises(ValueError,match='Unrecognized pending publication|differs from task output'): plan(run)
        report.write_text(reports['pipeline_info/pipeline_log.txt'])
        # Even the explicitly retained report paths may not be symlinks.
        versions=stage/'pipeline_info/software_versions.tsv'; versions.unlink()
        versions.symlink_to(next(c.raw.glob('*.fq.gz')))
        with pytest.raises(ValueError,match='Linked pending publication'): plan(run)
        versions.unlink(); versions.write_text(reports['pipeline_info/software_versions.tsv'])
    p=plan(run)
    roots={x['path'] for x in p['roots']}
    assert 'profiling-inputs' in roots
    if with_reports:
        assert ex.STAGED not in roots
        assert {f'{ex.STAGED}/metaphlan',f'{ex.STAGED}/humann'} <= roots
        assert p['retained_publications']==retained
        report=run/ex.STAGED/'pipeline_info/software_versions.tsv'
        original=report.read_bytes(); report.write_bytes(original+b'changed')
        with pytest.raises(ValueError,match='plan changed'): rc.apply(run,p['plan_sha256'],jobs_stopped=True)
        assert not (run/rc.START).exists()
        report.write_bytes(original); p=plan(run)
    else:
        assert ex.STAGED in roots
    before=inventory(c.raw); permanent=inventory(run/'results')
    receipt=rc.apply(run,p['plan_sha256'],jobs_stopped=True)
    assert not (run/'profiling-inputs').exists()
    if with_reports:
        assert not (run/ex.STAGED/'metaphlan').exists() and not (run/ex.STAGED/'humann').exists()
        assert receipt['retained_publications']==retained
        assert {str(f.relative_to(run)):sc.file_record(f) for f in (run/ex.STAGED).rglob('*') if f.is_file()}==retained
    else:
        assert not (run/ex.STAGED).exists()
    assert ca.verify_final(run)['status']=='complete'
    assert inventory(c.raw)==before and inventory(run/'results')==permanent


def test_changed_certified_task_command_refused(managed_fixture,monkeypatch):
    run=finished(managed_fixture,monkeypatch)
    task=run/'cohort-qc/work/ab/123456abcdef'
    (task/'.command.sh').write_text('not the certified command\n')
    before=inventory(run)
    with pytest.raises(ValueError,match='Task evidence differs from certificate'): plan(run)
    assert inventory(run)==before
