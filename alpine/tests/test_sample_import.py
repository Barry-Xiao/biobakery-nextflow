"""Synthetic 009C-1 discovery/import tests; no real reads or jobs."""
import copy
import fcntl
import os
from pathlib import Path
import shutil

import pytest
from test_sample_reuse import case, inventory
import analysis_run as ar
import database_manager as db
import sample_completion as sc
import sample_identity as si
import sample_import as imp
import sample_reuse as sr


def paths(case, run):
    reads, roots = ar.input_paths(run/'samplesheet.csv', str(case.raw), full_depth=True)
    db.atomic_json(run/'input-paths.json', {'reads': list(map(str, reads)),
                  'roots': sorted(map(str, roots)), 'reads_root': str(case.raw)})
    identity = db.read_json(run/'run-identity.json')[0]
    identity['files']['input-paths.json'] = db.hash_file(run/'input-paths.json')
    db.atomic_json(run/'run-identity.json', identity)
    (run/imp.LOCK).touch()


@pytest.fixture
def setup(case):
    paths(case, case.run)
    case.snapshot = si.processing_from_snapshot(case.run, case.here)
    case.publish('pe'); case.publish('se')
    root = case.base/'runs'; root.mkdir(); (root/'analysis').mkdir()
    source = root/'analysis'/'old'; case.run.rename(source)
    # Create independent destination snapshot only, as launcher would do.
    target = root/'analysis'/'new'; target.mkdir()
    for name in (*ar.snapshot_files('integrated_pilot'), 'run-identity.json', 'ready-status.json'):
        shutil.copyfile(source/name, target/name)
    shutil.copytree(source/'provenance', target/'provenance')
    (target/imp.LOCK).touch()
    # Simulate a distinct run identity using the same biological configuration:
    # a different resource-only settings snapshot must not invalidate reuse.
    (target/'settings.env').write_text('different synthetic scheduling settings')
    identity = db.read_json(target/'run-identity.json')[0]
    identity['files']['settings.env'] = db.hash_file(target/'settings.env')
    db.atomic_json(target/'run-identity.json', identity)
    snapshot = si.processing_from_snapshot(target, case.here)
    return case, root, source, target, snapshot


def plan(setup, sources=None):
    c,r,s,t,p = setup
    return imp.plan_for_run(c.records,p['processing'],r,t,c.raw,sources)


def execute(setup, p=None, **kwargs):
    c,r,s,t,snapshot = setup
    return imp.import_plan(plan(setup) if p is None else p,c.records,snapshot,c.here,c.raw,**kwargs)


def test_discover_bounded_and_read_only(setup):
    c,r,s,t,p = setup
    (r/'reference-build').mkdir(); (r/'misc').mkdir()
    shutil.copytree(s, r/'misc'/'nested', symlinks=True)
    (r/'alias').symlink_to(s, target_is_directory=True)
    before = inventory(c.base)
    result = plan(setup)
    assert result['source_runs'] == [str(s)]
    assert result['reused'] == ['pe','se'] and result['pending'] == ['pending']
    assert inventory(c.base) == before


def test_explicit_and_no_reuse(setup):
    c,r,s,t,p = setup
    external = c.base/'external'; shutil.copytree(s,external,symlinks=True)
    assert plan(setup,[external])['source_runs']==[str(external)]
    assert plan(setup,[])['pending']==sorted(c.records)
    assert execute(setup,plan(setup,[]))=={}
    assert not (t/sc.ROOT).exists()


def test_independent_import_and_duplicate_lineage(setup):
    c,r,s,t,p = setup
    before_source, before_raw = inventory(s), inventory(c.raw)
    receipts = execute(setup)
    assert sorted(receipts)==['pe','se']
    assert inventory(s)==before_source and inventory(c.raw)==before_raw
    for sample in receipts:
        a,b=sc.verify(s,sample),sc.verify(t,sample)
        assert a==b
        assert receipts[sample]['current_input']==c.records[sample]
        assert receipts[sample]['manifest_sha256']==db.hash_file(t/sc.ROOT/sample/sc.MANIFEST)
        for rel in a['files']:
            assert not (s/rel).samefile(t/rel)
        assert db.hash_file(s/sc.ROOT/sample/sc.MANIFEST)==db.hash_file(t/sc.ROOT/sample/sc.MANIFEST)
    assert not (t/'profiling-inputs').exists() and not (t/'analysis').exists()
    assert not (t/sc.ROOT/'pending').exists()
    # Copies of an identical manifest/lineage are not conflicting results.
    new = r/'third'
    result=sr.plan(c.records,p['processing'],[s,t],new,collapse_identical=True)
    assert result['reused']==['pe','se']
    assert all(len(result['samples'][x]['candidates'])==2 for x in result['reused'])
    shutil.rmtree(s) # synthetic source only, explicitly simulate later archival/removal
    assert sc.verify(t,'pe')['sample']=='pe'


def test_conflicting_distinct_certificates(setup):
    c,r,s,t,p=setup
    other=r/'analysis'/'different'; shutil.copytree(s,other,symlinks=True)
    mp=other/sc.ROOT/'pe'/sc.MANIFEST
    m=db.read_json(mp)[0]; m['source_run']='another_independent_execution'
    db.atomic_json(mp,m)
    db.atomic_json(mp.parent/sc.READY,{'schema_version':sc.SCHEMA,'sample':'pe','manifest_sha256':db.hash_file(mp)})
    with pytest.raises(sr.ReuseError,match='Multiple compatible'):
        plan(setup)


def test_source_lock_busy(setup):
    c,r,s,t,p=setup; planned=plan(setup)
    with (s/imp.LOCK).open('rb') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(ValueError,match='active controller'):
            execute(setup,planned)
    assert not (t/sc.ROOT).exists()


def test_inherited_controller_lock_preserved(setup):
    c,r,s,t,p=setup; planned=plan(setup)
    with (t/imp.LOCK).open('rb+') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert len(execute(setup,planned,target_lock_fd=f.fileno()))==2
        with (t/imp.LOCK).open('rb') as other:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other,fcntl.LOCK_SH|fcntl.LOCK_NB)


def test_wrong_inherited_descriptor_rejected(setup):
    c,r,s,t,p=setup
    with (s/imp.LOCK).open('rb') as f, pytest.raises(ValueError,match='lock changed'):
        execute(setup,target_lock_fd=f.fileno())
    assert not (t/sc.ROOT).exists()


def test_corruption_after_planning(setup):
    c,r,s,t,p=setup; planned=plan(setup)
    output=s/sc.native_paths('pe')['genefamilies']; output.write_text('corrupt')
    with pytest.raises(sr.ReuseError,match='integrity mismatch'):
        execute(setup,planned)
    assert not (t/sc.ROOT).exists()


def test_existing_destination_blocks_all_imports(setup):
    c,r,s,t,p=setup; planned=plan(setup)
    path=t/sc.native_paths('se')['genefamilies']; path.parent.mkdir(parents=True); path.write_text('existing')
    with pytest.raises(ValueError,match='already exists'):
        execute(setup,planned)
    assert path.read_text()=='existing' and not (t/sc.ROOT).exists()


def test_target_link_to_raw_rejected(setup):
    c,r,s,t,p=setup; planned=plan(setup); before=inventory(c.raw)
    (t/'results').symlink_to(c.raw,target_is_directory=True)
    with pytest.raises(db.DatabaseError,match='Not a real directory'):
        execute(setup,planned)
    assert inventory(c.raw)==before and not (t/sc.ROOT).exists()


def test_historical_explicit_root_protected(setup):
    c,r,s,t,p=setup
    raw=db.read_json(s/'input-paths.json')[0]; raw['roots'].append(str(t.parent))
    db.atomic_json(s/'input-paths.json',raw)
    identity=db.read_json(s/'run-identity.json')[0]
    identity['files']['input-paths.json']=db.hash_file(s/'input-paths.json')
    db.atomic_json(s/'run-identity.json',identity)
    with pytest.raises(ValueError,match='protected raw directory'):
        plan(setup)


def test_modified_path_inventory_rejected(setup):
    c,r,s,t,p=setup
    (s/'input-paths.json').write_text('{}')
    with pytest.raises(ValueError,match='inventory changed'):
        plan(setup)


def test_changed_plan_rejected(setup):
    c,r,s,t,p=setup; planned=plan(setup)
    planned['plan_sha256']='f'*64
    with pytest.raises(ValueError,match='plan changed'):
        execute(setup,planned)
    assert not (t/sc.ROOT).exists()


def test_insufficient_space_before_writes(setup,monkeypatch):
    c,r,s,t,p=setup; planned=plan(setup)
    monkeypatch.setattr(imp.shutil,'disk_usage',lambda path: shutil._ntuple_diskusage(1,1,0))
    with pytest.raises(ValueError,match='Insufficient filesystem'):
        execute(setup,planned)
    assert not (t/sc.ROOT).exists()


def test_copy_failure_preserves_partial_and_no_marker(setup,monkeypatch):
    c,r,s,t,p=setup; planned=plan(setup)
    source_before,raw_before=inventory(s),inventory(c.raw)
    original=imp.copy_exact
    def fail(source,target,expected):
        original(source,target,expected)
        raise OSError('synthetic interrupted copy')
    monkeypatch.setattr(imp,'copy_exact',fail)
    with pytest.raises(OSError,match='interrupted'):
        execute(setup,planned)
    assert not (t/sc.ROOT/'pe'/sc.READY).exists()
    assert inventory(s)==source_before and inventory(c.raw)==raw_before
    assert any(p.is_file() for p in (t/'results').rglob('*'))
    with pytest.raises(ValueError,match='already exists'):
        execute(setup,planned)


def test_plan_only_mode_rejected(setup):
    c,r,s,t,p=setup; planned=plan(setup)
    bad=copy.deepcopy(p); bad['source_mode']='analysis_plan'
    with pytest.raises(ValueError,match='Plan-only'):
        imp.import_plan(planned,c.records,bad,c.here,c.raw)
    assert not (t/sc.ROOT).exists()


def test_imported_lineage_survives_second_import(setup):
    c,r,s,t,p=setup
    execute(setup)
    third=r/'analysis'/'third'; third.mkdir()
    for name in (*ar.snapshot_files('integrated_pilot'), 'run-identity.json', 'ready-status.json'):
        shutil.copyfile(t/name,third/name)
    shutil.copytree(t/'provenance',third/'provenance'); (third/imp.LOCK).touch()
    shutil.rmtree(s)  # synthetic old result only
    snapshot=si.processing_from_snapshot(third,c.here)
    planned=imp.plan_for_run(c.records,snapshot['processing'],r,third,c.raw)
    assert planned['source_runs']==[str(t)]
    receipts=imp.import_plan(planned,c.records,snapshot,c.here,c.raw)
    for sample,receipt in receipts.items():
        assert receipt['source_run']==str(t) and receipt['original_run']==c.run.name
        assert str(c.raw) in receipt['historical_raw_roots']
        assert sc.verify(third,sample)==sc.verify(t,sample)


def test_missing_import_receipt_rejected(setup):
    c,r,s,t,p=setup
    execute(setup)
    (t/sc.ROOT/'pe'/imp.RECEIPT).unlink()  # synthetic corruption
    third=r/'analysis'/'third'; third.mkdir()
    for name in (*ar.snapshot_files('integrated_pilot'), 'run-identity.json', 'ready-status.json'):
        shutil.copyfile(t/name,third/name)
    with pytest.raises(ValueError,match='missing its reuse receipt'):
        imp.plan_for_run(c.records,p['processing'],r,third,c.raw,[t])


def test_source_lock_missing_not_created(setup):
    c,r,s,t,p=setup; planned=plan(setup)
    (s/imp.LOCK).unlink() # synthetic fixture only
    with pytest.raises(FileNotFoundError):
        execute(setup,planned)
    assert not (s/imp.LOCK).exists() and not (t/sc.ROOT).exists()


def test_source_lock_link_never_opened_for_write(setup):
    c,r,s,t,p=setup; planned=plan(setup)
    (s/imp.LOCK).unlink(); (s/imp.LOCK).symlink_to(Path(c.records['pe']['files']['R1']['path']))
    before=inventory(c.raw)
    with pytest.raises(db.DatabaseError,match='links are prohibited'):
        execute(setup,planned)
    assert inventory(c.raw)==before and not (t/sc.ROOT).exists()


def test_target_lock_busy(setup):
    c,r,s,t,p=setup; planned=plan(setup)
    with (t/imp.LOCK).open('rb+') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(ValueError,match='active controller'):
            execute(setup,planned)
    assert not (t/sc.ROOT).exists()
