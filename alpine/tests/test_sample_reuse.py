"""Read-only reuse planning against real schema-2 synthetic certificates."""
import copy
import os
from pathlib import Path
import shutil

import pytest
import test_sample_completion as fixtures
import sample_completion as sc
import sample_identity as si
import sample_reuse as sr
import database_manager as db


@pytest.fixture
def case():
    fixture = fixtures.CompletionTests()
    try:
        fixture.setUp()
        yield fixture
    finally:
        fixture.doCleanups()


def planning(case, inputs=None, sources=None, processing=None, target=None):
    return sr.plan(case.records if inputs is None else inputs,
                   case.snapshot['processing'] if processing is None else processing,
                   [case.run] if sources is None else sources,
                   case.base/'next_run' if target is None else target)


def inventory(root):
    # Deliberately exclude filesystem-managed atime; this is a read-only audit.
    result = {}
    for p in [root, *sorted(root.rglob('*'))]:
        s = p.lstat()
        result[str(p.relative_to(root))] = (s.st_mode, s.st_ino, s.st_size,
            s.st_mtime_ns, s.st_ctime_ns,
            os.readlink(p) if p.is_symlink() else db.hash_file(p) if p.is_file() else None)
    return result


def test_mixed_read_only_and_cache_independent(case):
    case.publish('pe'); case.publish('se')
    for d in ('analysis','preprocessing','profiling-inputs'):
        shutil.rmtree(case.run/d)  # synthetic work only
    before = inventory(case.base)
    p = planning(case)
    assert p['reused'] == ['pe','se'] and p['pending'] == ['pending']
    assert p['samples']['pending']['candidates'][0]['state'] == 'missing'
    assert p['samples']['pe']['selected']['manifest_sha256'] == db.hash_file(case.certificate()/sc.MANIFEST)
    assert p['plan_sha256'] == si.digest({k:v for k,v in p.items() if k!='plan_sha256'})
    assert not (case.base/'next_run').exists()
    assert inventory(case.base) == before


def test_subset_order_and_single_end(case):
    case.publish('se'); case.publish('pe')
    a = planning(case)
    b = planning(case, inputs=dict(reversed(list(case.records.items()))))
    assert a == b
    for sample in ('se','pe'):
        p = planning(case, inputs={sample:case.records[sample]})
        assert p['reused'] == [sample] and not p['pending']
        assert p['samples'][sample] == a['samples'][sample]


def test_no_previous_runs(case):
    p = planning(case, sources=[])
    assert not p['reused'] and p['pending'] == sorted(case.records)
    assert all(not x['candidates'] for x in p['samples'].values())


def test_missing_and_incomplete(case):
    p = planning(case)
    assert all(x['candidates'][0]['state']=='missing' for x in p['samples'].values())
    case.publish('pe')
    incomplete = case.certificate('se'); incomplete.mkdir()
    (incomplete/sc.MANIFEST).write_text('partial synthetic certificate')
    p = planning(case)
    assert p['reused'] == ['pe'] and p['pending'] == ['pending','se']
    assert p['samples']['se']['candidates'][0]['state'] == 'incomplete'
    assert (incomplete/sc.MANIFEST).read_text() == 'partial synthetic certificate'


def test_moved_inputs_and_results(case):
    case.publish('se')
    old = case.records['se']; src = Path(old['files']['R1']['path'])
    new_raw = case.base/'other_raw'; new_raw.mkdir()
    shutil.copyfile(src, new_raw/src.name)  # copy synthetic reads, leave original intact
    record = si.input_record('se','mgx','SE',{'R1':si.fingerprint_file(new_raw/src.name)})
    moved = case.base/'relocated_run'; case.run.rename(moved)
    p = planning(case, inputs={'se':record}, sources=[moved])
    assert p['reused'] == ['se'] and src.exists()
    assert p['samples']['se']['selected']['source_run'] == str(moved)
    assert p['samples']['se']['selected']['original_run'] == case.run.name


def test_changed_input_is_pending(case):
    case.publish('se')
    raw = case.base/'changed_fixture'; raw.mkdir()
    p = raw/'se.fq.gz'; case.fastq(p,3)
    record = si.input_record('se','mgx','SE',{'R1':si.fingerprint_file(p)})
    result = planning(case, inputs={'se':record})
    assert result['pending'] == ['se']
    assert result['samples']['se']['candidates'][0]['differences'] == ['input_identity']


@pytest.mark.parametrize('key', ['processing_version','science','images','reference'])
def test_scientific_incompatibility(case,key):
    case.publish('pe'); old = copy.deepcopy(case.snapshot['processing'])
    if key=='processing_version': old[key]='2'
    else:
        field = next(k for k in old[key] if k!='reference_version')
        old[key][field]='c'*64
    current = si.processing_record(old['processing_version'],old['science'],old['images'],old['reference'])
    result = planning(case,processing=current)
    assert not result['reused']
    assert result['samples']['pe']['candidates'][0]['differences'] == [key]


def test_conflicting_sources_no_implicit_priority(case):
    case.publish('pe')
    another = case.base/'another_run'; shutil.copytree(case.run,another,symlinks=True)
    for paths in ([case.run,another],[another,case.run]):
        with pytest.raises(sr.ReuseError,match='Multiple compatible'):
            planning(case,sources=paths)
    assert planning(case,sources=[another])['reused']==['pe']


def test_disjoint_sources(case):
    case.publish('pe'); case.publish('se')
    another = case.base/'another_run'; shutil.copytree(case.run,another,symlinks=True)
    # Remove only certificates in synthetic fixtures to simulate partial runs.
    shutil.rmtree(another/sc.ROOT/'pe'); shutil.rmtree(case.certificate('se'))
    a = planning(case,sources=[case.run,another]); b=planning(case,sources=[another,case.run])
    assert a==b and a['reused']==['pe','se']
    assert a['samples']['pe']['selected']['source_run']==str(case.run)
    assert a['samples']['se']['selected']['source_run']==str(another)


@pytest.mark.parametrize('damage',['missing_output','same_size','bad_marker','unknown_schema','linked_marker'])
def test_corrupt_completed_certificate_stops(case,damage):
    case.publish('pe'); folder=case.certificate()
    output=case.run/sc.native_paths('pe')['genefamilies']
    marker=folder/sc.READY
    if damage=='missing_output': output.unlink()
    elif damage=='same_size': output.write_text(output.read_text().replace('0.5','0.6'))
    elif damage=='bad_marker': marker.write_text('not json')
    elif damage=='unknown_schema':
        data=db.read_json(marker)[0]; data['schema_version']=99; db.atomic_json(marker,data)
    else:
        moved=case.base/'marker'; marker.rename(moved); marker.symlink_to(moved)
    with pytest.raises(sr.ReuseError,match='Cannot verify previous result'):
        planning(case)


def test_corruption_even_if_processing_incompatible(case):
    case.publish('pe'); (case.run/sc.native_paths('pe')['pathcoverage']).unlink()
    old=case.snapshot['processing']; different=si.processing_record('2',old['science'],old['images'],old['reference'])
    with pytest.raises(sr.ReuseError,match='Cannot verify previous result'):
        planning(case,processing=different)


def test_overlaps_and_aliases(case):
    alias=case.base/'alias'; alias.symlink_to(case.base,target_is_directory=True)
    with pytest.raises(sr.ReuseError,match='Duplicate or overlapping'):
        planning(case,sources=[case.run,alias/case.run.name])
    with pytest.raises(sr.ReuseError,match='overlaps target'):
        planning(case,target=alias/case.run.name/'nested')
    with pytest.raises(ValueError,match='protected raw'):
        planning(case,target=alias/case.raw.name/'nested')
    with pytest.raises(ValueError,match='protected raw'):
        planning(case,sources=[case.raw])


def test_linked_manifest_root_rejected(case):
    elsewhere=case.base/'elsewhere'; elsewhere.mkdir()
    (case.run/sc.ROOT).symlink_to(elsewhere,target_is_directory=True)
    with pytest.raises(sr.ReuseError,match='Cannot verify previous result'):
        planning(case)


def test_missing_source_run_rejected(case):
    with pytest.raises(FileNotFoundError):
        planning(case,sources=[case.base/'typo'])


def test_current_input_drift_rejected(case):
    p=Path(case.records['se']['files']['R1']['path'])
    # This is a deliberately corrupted synthetic fixture, not a pipeline action.
    p.write_bytes(p.read_bytes()+b'x')
    with pytest.raises(ValueError,match='Input metadata changed'):
        planning(case)


def test_old_raw_not_needed_but_original_directory_protected(case):
    case.publish('se')
    old = case.records['se']
    path = Path(old['files']['R1']['path'])
    new_raw = case.base/'new_raw'; new_raw.mkdir()
    shutil.copyfile(path, new_raw/path.name)
    current = si.input_record('se','mgx','SE',{'R1':si.fingerprint_file(new_raw/path.name)})
    # Hide the synthetic old directory; do not delete its inputs.
    case.raw.rename(case.base/'hidden_old_raw')
    assert planning(case,inputs={'se':current})['reused']==['se']
    with pytest.raises(sr.ReuseError,match='historical protected raw'):
        planning(case,inputs={'se':current},target=case.raw/'new_run')


def test_compatible_and_incompatible_sources(case):
    case.publish('se')
    another = case.base/'older_run'; shutil.copytree(case.run,another,symlinks=True)
    # Model a valid certificate from a different biological processing version.
    mpath=another/sc.ROOT/'se'/sc.MANIFEST
    old=db.read_json(mpath)[0]; p=old['processing']
    old['processing']=si.processing_record('2',p['science'],p['images'],p['reference'])
    db.atomic_json(mpath,old)
    db.atomic_json(mpath.parent/sc.READY,{'schema_version':sc.SCHEMA,'sample':'se','manifest_sha256':db.hash_file(mpath)})
    plan=planning(case,inputs={'se':case.records['se']},sources=[another,case.run])
    row=plan['samples']['se']; assert row['selected']['source_run']==str(case.run)
    assert sorted(c['state'] for c in row['candidates'])==['compatible','incompatible']
