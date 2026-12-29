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


def test_staged_and_handoff_ownership(managed_fixture,monkeypatch):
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
    p=plan(run)
    assert {'profiling-inputs',ex.STAGED}<={x['path'] for x in p['roots']}
    before=inventory(c.raw); permanent=inventory(run/'results')
    rc.apply(run,p['plan_sha256'],jobs_stopped=True)
    assert not (run/ex.STAGED).exists() and not (run/'profiling-inputs').exists()
    assert inventory(c.raw)==before and inventory(run/'results')==permanent


def test_changed_certified_task_command_refused(managed_fixture,monkeypatch):
    run=finished(managed_fixture,monkeypatch)
    task=run/'cohort-qc/work/ab/123456abcdef'
    (task/'.command.sh').write_text('not the certified command\n')
    before=inventory(run)
    with pytest.raises(ValueError,match='Task evidence differs from certificate'): plan(run)
    assert inventory(run)==before
