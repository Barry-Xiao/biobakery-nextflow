"""Read-only storage/recovery audit using synthetic certified runs."""
import os
import hashlib
from pathlib import Path
import shlex

import pytest
from test_sample_reuse import case, inventory
import test_cohort_aggregation as fixture
import analysis_run as ar
import cohort_aggregation as ca
import database_manager as db
import sample_completion as sc
import sample_import as imp
import run_retention as rr


@pytest.fixture
def managed_fixture(case, monkeypatch):
    original = fixture.new_target

    def new_target(*args, **kwargs):
        root, source, run = original(*args, **kwargs)
        settings = dict.fromkeys(ar.SETTINGS, '')
        settings.update(RUN_ROOT=str(root), DB_ROOT=str(case.base/'db'),
                        PROFILE_SIF=str(case.base/'profile.sif'),
                        PREPROCESS_SIF=str(case.base/'qc.sif'))
        (run/'settings.env').write_text(''.join(f'export {k}={shlex.quote(v)}\n' for k,v in settings.items()))
        identity = db.read_json(run/'run-identity.json')[0]
        identity['files']['settings.env'] = db.hash_file(run/'settings.env')
        db.atomic_json(run/'run-identity.json', identity)
        return root, source, run

    monkeypatch.setattr(fixture, 'new_target', new_target)
    return case


def complete(case, monkeypatch):
    run, _, _ = fixture.aggregate(case, monkeypatch)
    (run/'controller.exit').write_text('0\n')
    return run


def test_complete_inventory_read_only(managed_fixture, monkeypatch):
    c = managed_fixture; run = complete(c, monkeypatch)
    work = run/'cohort-qc/work/ab/123456abcdef'
    (work/'temporary').write_bytes(b'x'*200)
    (work/'raw-link').symlink_to(c.raw)
    before = inventory(c.base)
    with imp.lock(run,False): report = rr.audit(run)
    assert report['state']=='cohort_verified' and report['controller_exit']==0
    assert report['certified_samples']==['pe','se'] and report['recovery']=='none_needed'
    assert report['deletion_authorized'] is False
    group=next(g for g in report['groups'] if g['path']=='cohort-qc/work')
    assert group['classification']=='review_candidate_only' and group['linked_entries']==1
    assert group['logical_bytes']>=200
    assert not any(g['path'].startswith('results') for g in report['groups'])
    assert inventory(c.base)==before


def test_sample_only_retains_all(managed_fixture, monkeypatch):
    c=managed_fixture
    run,_,_,_=fixture.certify_cohort(c,monkeypatch,reuse='mixed')
    (run/'controller.exit').write_text('0\n')
    before=inventory(c.base)
    with imp.lock(run,False): report=rr.audit(run)
    assert report['state']=='samples_certified_only'
    assert report['certified_samples']==['pe','se']
    assert report['review_candidate_logical_bytes']==0
    assert all(g['classification']=='retain_incomplete_run' for g in report['groups'])
    assert inventory(c.base)==before


def test_partial_certificate_recovery(managed_fixture, monkeypatch):
    c=managed_fixture
    _,_,run=fixture.new_target(c,['pe','se'],[],('pe',))
    # Incomplete publication: marker absent; preserve it, do not parse it.
    folder=run/sc.ROOT/'pe'; folder.mkdir(parents=True)
    (folder/sc.MANIFEST).write_text('partial')
    (run/'controller.exit').write_text('2\n')
    before=inventory(c.base)
    with imp.lock(run,False): report=rr.audit(run)
    assert report['state']=='incomplete' and report['sample_states']=={'pe':'incomplete','se':'missing'}
    assert report['recovery']=='new_run_after_confirming_old_jobs_stopped'
    assert report['review_candidate_logical_bytes']==0 and inventory(c.base)==before


def test_hardlinks_and_nested_mounts_excluded(managed_fixture, monkeypatch):
    c=managed_fixture; run=complete(c,monkeypatch)
    work=run/'cohort-qc/work/ab/123456abcdef'
    raw=next(c.raw.glob('*.fq.gz'))
    os.link(raw,work/'hardlink')  # synthetic raw only; must never count this as reclaimable
    nested=work/'mount'; nested.mkdir(); (nested/'not-owned').write_bytes(b'x'*12345)
    real=rr.mount_points
    monkeypatch.setattr(rr,'mount_points',lambda:real()|{nested.resolve()})
    def hardlink_identity():
        s=raw.stat()
        return (s.st_ino,s.st_nlink,s.st_mode,s.st_size,s.st_mtime_ns,s.st_ctime_ns,hashlib.sha256(raw.read_bytes()).hexdigest())
    before=hardlink_identity()
    with imp.lock(run,False): report=rr.audit(run)
    group=next(g for g in report['groups'] if g['path']=='cohort-qc/work')
    assert group['classification']=='retain_unsafe_entries'
    assert group['hardlinked_entries']==1 and group['blocked']==['ab/123456abcdef/mount']
    assert hardlink_identity()==before and (work/'hardlink').samefile(raw)
    assert (nested/'not-owned').stat().st_size==12345


def test_linked_group_rejected(managed_fixture, monkeypatch):
    c=managed_fixture; run=complete(c,monkeypatch)
    (run/'profiling-inputs').symlink_to(c.raw, target_is_directory=True)
    with imp.lock(run,False), pytest.raises(db.DatabaseError,match='Not a real directory'):
        rr.audit(run)


def test_corrupt_final_and_changed_snapshot_stop(managed_fixture, monkeypatch):
    c=managed_fixture; run=complete(c,monkeypatch)
    p=run/ca.FINAL/ca.FUNC/'merged/ko.cpm.tsv'
    p.write_bytes(p.read_bytes()+b'\n')
    with imp.lock(run,False), pytest.raises(ValueError,match='integrity mismatch'):
        rr.audit(run)
    (run/'settings.env').write_text('changed')
    with imp.lock(run,False), pytest.raises(ValueError,match='Run snapshot changed'):
        rr.audit(run)


def test_active_lock_refused(managed_fixture, monkeypatch):
    c=managed_fixture; _,_,run=fixture.new_target(c,['pe','se'],[],())
    with imp.lock(run,True), pytest.raises(ValueError,match='active controller'):
        with imp.lock(run,False): rr.audit(run)


def test_missing_exit_and_unverified_trace_retained(managed_fixture, monkeypatch):
    c=managed_fixture; run=complete(c,monkeypatch)
    (run/'controller.exit').unlink()  # synthetic completed run without exit evidence
    with imp.lock(run,False): report=rr.audit(run)
    assert report['state']=='cohort_verified_exit_unconfirmed'
    assert report['review_candidate_logical_bytes']==0
    (run/'controller.exit').write_text('0\n')
    trace=run/'cohort-qc/reports/trace.tsv'
    trace.write_text(trace.read_text()+'aa/bbb\textra\tFAILED\t1\n')
    with imp.lock(run,False): report=rr.audit(run)
    group=next(g for g in report['groups'] if g['path']=='cohort-qc/work')
    assert group['trace']=='not_all_completed' and group['classification']=='retain_unverified_trace'


def test_partial_run_certified_sample_preserved(managed_fixture, monkeypatch):
    c=managed_fixture
    run,_,_,_=fixture.certify_cohort(c,monkeypatch,reuse='mixed')
    # Remove only a marker in a synthetic fixture, to represent an interrupted
    # publication after one valid sample; the other sample stays certified.
    (run/sc.ROOT/'se'/sc.READY).unlink()
    (run/'controller.exit').write_text('2\n')
    before=inventory(c.base)
    with imp.lock(run,False): report=rr.audit(run)
    assert report['state']=='incomplete'
    assert report['certified_samples']==['pe'] and report['uncertified_samples']==['se']
    assert report['review_candidate_logical_bytes']==0 and inventory(c.base)==before
