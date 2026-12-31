"""Release provenance, strict image approval and read-only status."""
import hashlib
import json
from pathlib import Path
import re
import shutil
from unittest.mock import patch

import pytest
from test_project_config import BASE, layout, configured, load, site
from test_project_runtime import engine, create
from test_project_cli import invoke
import container_release as cr
import launcher_preflight as lp
import project_db as pdb
import project_config as pc
import analysis_run as ar
import project_runtime as pr


@pytest.mark.parametrize('prefix,count,digest', [
    ('PROFILE', 544, 'f4a421cbcaf8e1ea5f909350f6aa6ced31714e9e2dabcd80e9480fad1d262243'),
    ('PREPROCESS', 144, '4742f89cd9405f963e9fa6193e9bbbb47cc344871ac06c9738ea37320f0c11ef'),
])
def test_archived_release(prefix, count, digest):
    record, _ = cr.release(BASE, prefix, 'v1')
    assert record['validated_image_sha256'] == digest
    assert record['conda_package_count'] == count
    directory = BASE/'containers'/cr.KINDS[prefix]/'v1'
    assert (directory/'historical.def').read_bytes() == (BASE/'containers'/(cr.KINDS[prefix]+'.def')).read_bytes()
    lock = (directory/'conda-explicit.txt').read_text().splitlines()
    urls = [s for s in lock if s and not s.startswith(('#', '@'))]
    assert lock.count('@EXPLICIT') == 1 and len(urls) == count == len(set(urls))
    assert all(re.fullmatch(r'https://conda\.anaconda\.org/(conda-forge|bioconda)/(linux-64|noarch)/[A-Za-z0-9_.+-]+#[0-9a-f]{32,64}', s) for s in urls)
    assert record['base_image']['digest'] == 'sha256:8d0d4cad074afe3ac93b58dce88bd2659153d3fa6de3a6968f501710e8d3c832'
    labels = json.loads((directory/'inspect.json').read_text())['data']['attributes']['labels']
    assert labels['org.opencontainers.image.base.digest'] == record['base_image']['digest']
    if prefix == 'PROFILE':
        assert record['source']['sha256'] == 'd018ddbbe45f5e3e11080620b4ae5f1737ba213d2c8cecdc8237859f853b2287'
        assert (directory/'aligners-before.sha256').read_bytes() == (directory/'aligners.sha256').read_bytes()
    else:
        assert record['embedded_scripts_archived'] is True
        assert record['evidence']['preprocessing_report.py'] == '0e8df91080ebfa54bab3c6a8314e260b0c5013b3adf31405b6e0ce75d4bd336c'
        assert (directory/'preprocessing_report.py').read_bytes() != (BASE/'bin/preprocessing_report.py').read_bytes()


def test_status_missing_and_orphan_sidecar(layout, capsys):
    root, _, _ = configured(layout)
    image = root.parent/'profile.sif'
    sidecar = Path(str(image)+'.sha256')
    image.unlink(); sidecar.unlink()
    assert invoke(layout, 'container', 'status') == 2
    rows = json.loads(capsys.readouterr().out)['containers']
    assert [row['state'] for row in rows] == ['missing', 'ready']
    assert not image.exists() and not sidecar.exists()
    sidecar.write_text('a'*64)
    assert invoke(layout, 'container', 'status') == 2
    rows = json.loads(capsys.readouterr().out)['containers']
    assert [row['state'] for row in rows] == ['missing', 'ready']
    assert sidecar.read_text() == 'a'*64


def test_new_local_checksum_not_release_approval(layout, capsys):
    root, _, _ = configured(layout)
    image = root.parent/'profile.sif'
    image.write_bytes(b'unapproved synthetic image')
    Path(str(image)+'.sha256').write_text(hashlib.sha256(image.read_bytes()).hexdigest()+'  new-image\n')
    assert invoke(layout, 'container', 'status') == 2
    assert json.loads(capsys.readouterr().out)['containers'][0]['state'] == 'unrecognized_image'
    assert invoke(layout, 'check') == 2
    assert 'approved' in capsys.readouterr().err


def test_evidence_tamper_refused(layout):
    _, alpine, _ = configured(layout)
    (alpine/'containers/profiling/v1/conda-explicit.txt').write_text('@EXPLICIT\n')
    with pytest.raises(pc.ConfigError, match='evidence changed'):
        load(layout, 'container-status').verify_images()


def test_project_analysis_and_db_prepare_refuse_unapproved_image(engine):
    c, root = engine
    c.image.write_bytes(b'unapproved synthetic image')
    Path(str(c.image)+'.sha256').write_text(hashlib.sha256(c.image.read_bytes()).hexdigest()+'  new-image\n')
    with pytest.raises(lp.PreflightError, match='approved'):
        create(engine)
    with pytest.raises(lp.PreflightError, match='approved'):
        pdb.create(root,c.here)
    assert not list((root/'runs').iterdir())
    assert not c.m.root.exists()


def test_project_analysis_refuses_unapproved_preprocessing(engine):
    c, root = engine
    qc = c.base/'qc.sif'
    qc.write_bytes(b'unapproved qc')
    Path(str(qc)+'.sha256').write_text(hashlib.sha256(qc.read_bytes()).hexdigest()+'  qc\n')
    with pytest.raises(lp.PreflightError, match='approved'):
        create(engine)
    assert not list((root/'runs').iterdir())


def test_project_verification_never_reads_legacy_sidecars(engine):
    c, root = engine
    qc = c.base/'qc.sif'
    # Both missing and invalid sidecars are irrelevant to the project catalog.
    Path(str(c.image)+'.sha256').unlink()
    Path(str(qc)+'.sha256').write_text('not a checksum\n')
    with patch.object(lp, 'image_identity', side_effect=AssertionError('legacy verifier invoked')):
        cfg = pc.load_project(root, 'analysis', c.here)
        assert len(cfg.verify_images()) == 2
        run = create(engine)
        settings = pr.runtime_settings(cfg.settings, root, cfg.analysis_files['resources.json'])
        ar.inspect_run_site(run, c.here, settings)
        ar.check_qc_image(run, c.here, settings)
        infrastructure = pdb.create(root, c.here)
        assert pdb.verify(infrastructure, c.here)['action'] == 'prepare'
    assert not Path(str(c.image)+'.sha256').exists()
    assert Path(str(qc)+'.sha256').read_text() == 'not a checksum\n'
    with pytest.raises(lp.PreflightError, match='sidecar'):
        lp.image_identity(c.image)


def test_catalog_discovers_new_curated_container_release(layout):
    root, alpine, _ = configured(layout)
    catalog = alpine/'containers/profiling'
    shutil.copytree(catalog/'v1', catalog/'v2')
    p = catalog/'v2/release.json'
    record = json.loads(p.read_text())
    record['version'] = 'v2'
    p.write_text(json.dumps(record))
    site(root, PROFILE_VERSION='v2')
    assert len(load(layout, 'analysis').verify_images()) == 2
    record['compatible_reference_versions'] = ['v2']
    p.write_text(json.dumps(record))
    with pytest.raises(pc.ConfigError, match='not validated with selected DB_VERSION'):
        load(layout, 'analysis')
    site(root, PROFILE_VERSION='v3')
    with pytest.raises(pc.ConfigError, match='Unsupported PROFILE_VERSION'):
        load(layout, 'analysis')
