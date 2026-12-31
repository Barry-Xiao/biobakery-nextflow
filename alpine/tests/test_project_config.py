"""Read-only project configuration tests; no real downloads, jobs or containers."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from unittest.mock import patch

import pytest
from fixture_paths import safe_temporary_directory

BASE = Path(__file__).absolute().parents[1]
sys.path.insert(0, str(BASE / 'bin'))
import database_manager as db
import project_config as pc
import project_init as pi
import launcher_preflight as lp


@pytest.fixture
def layout():
    with safe_temporary_directory() as tmp:
        parent = Path(tmp)
        alpine = parent / 'repo/alpine'
        conf = alpine / 'conf'
        conf.mkdir(parents=True)
        for name in (*pi.TEMPLATES.values(), 'project-README.md'):
            shutil.copyfile(BASE / 'conf' / name, conf / name)
        shutil.copytree(BASE / 'conf/references', conf / 'references')
        root = pi.initialize(parent / 'project', alpine)
        raw = parent / 'raw'
        raw.mkdir()
        (raw / 'read.fastq.gz').write_bytes(b'untouched synthetic bytes')
        yield root, alpine, raw


def site(root, **updates):
    p = root / 'config/site.env'
    data = pc.parse_site(p.read_bytes())
    data.update({k: str(v) for k, v in updates.items()})
    p.write_text(''.join(f'{k}={v}\n' for k, v in data.items()))
    return p


def fixture_releases(alpine, profile, qc):
    # Only synthetic checkouts receive synthetic approved image identities.
    for kind, image in (('profiling', profile), ('preprocessing', qc)):
        dest = alpine/'containers'/kind/'v1'
        shutil.copytree(BASE/'containers'/kind/'v1', dest)
        record = json.loads((dest/'release.json').read_text())
        record['validated_image_sha256'] = hashlib.sha256(image.read_bytes()).hexdigest()
        record['evidence_scope'] = 'Synthetic test fixture; not a production release.'
        (dest/'release.json').write_text(json.dumps(record)+'\n')


def configured(layout):
    root, alpine, raw = layout
    parent = root.parent
    site(root, READS_ROOT=raw, READ_TYPE='paired', DB_ROOT=parent / 'db',
         SLURM_ACCOUNT='example-account', PROFILE_SIF=parent / 'profile.sif',
         PREPROCESS_SIF=parent / 'qc.sif')
    for name in ('profile.sif', 'qc.sif'):
        p = parent / name
        p.write_bytes(name.encode())
        Path(str(p) + '.sha256').write_text(hashlib.sha256(p.read_bytes()).hexdigest() + '  old-path\n')
    fixture_releases(alpine, parent/'profile.sif', parent/'qc.sif')
    return root, alpine, raw


def load(layout, operation):
    return pc.load_project(layout[0], operation, layout[1])


def test_template_is_valid_literal_configuration(layout):
    root, _, _ = layout
    data = pc.parse_site((root / 'config/site.env').read_bytes())
    assert set(data) == pc.KEYS
    assert data['CONTROLLER_TIME'] == '7-00:00:00'
    assert data['DB_POLICY'] == 'auto'
    assert pc.parse_site(b'READ_TYPE=paired # layout\r\n') == {'READ_TYPE': 'paired'}


@pytest.mark.parametrize('text,match', [
    ('READ_TYPE=paired\nREAD_TYPE=single', 'duplicate'),
    ('RUN_ROOT=/tmp/runs', 'unknown or legacy'),
    ('BIND_ROOTS=/tmp', 'unknown or legacy'),
    ('QUEUE_SIZE=50', 'unknown or legacy'),
    ('METAPHLAN_DB=/tmp/db', 'unknown or legacy'),
    ('READS_ROOT=$HOME/raw', 'literal'),
    ('READS_ROOT=$(touch /tmp/never)', 'literal'),
    ('export READ_TYPE=paired', 'literal'),
    ('READ_TYPE=paired;exit', 'literal'),
    ('READS_ROOT="/tmp/raw"', 'literal'),
])
def test_reject_shell_and_legacy_syntax(text, match):
    with pytest.raises(pc.ConfigError, match=match):
        pc.parse_site(text.encode())


def test_sample_and_pilot_do_not_need_installation(layout):
    root, _, raw = layout
    site(root, READS_ROOT=raw, READ_TYPE='paired')
    for name in ('resources.json', 'preprocessing.json', 'profiling.yaml'):
        (root / 'config' / name).unlink()
    with patch.object(db, 'Manager', side_effect=AssertionError('database inspected')), \
         patch.object(lp, 'image_identity', side_effect=AssertionError('SIF inspected')):
        result = load(layout, 'samples')
        assert result.raw_root == raw and result.run_root == root / 'runs'
        assert result.db_root is None and not result.images
        site(root, READ_TYPE='CHANGE_ME')
        assert load(layout, 'pilot').raw_root == raw
        with pytest.raises(pc.ConfigError, match='READ_TYPE'):
            load(layout, 'samples')


@pytest.mark.parametrize('legacy', [None, 'RUN_ROOT=/wrong\n', '$(exit 99)\n', 'invalid shell (\n'])
def test_no_legacy_or_environment_fallback(layout, legacy):
    root, alpine, raw = configured(layout)
    old = alpine / 'site.env'
    if legacy is not None:
        old.write_text(legacy)
    original = Path.read_bytes
    def guarded(path):
        if path == old:
            raise AssertionError('legacy site.env read')
        return original(path)
    with patch.object(Path, 'read_bytes', guarded), patch.dict(os.environ, {
        'DB_ROOT': '/wrong', 'READS_ROOT': '/wrong', 'RUN_ROOT': '/wrong', 'SLURM_ACCOUNT': 'wrong',
    }):
        result = load(layout, 'analysis')
        assert result.raw_root == raw
        assert result.db_root == root.parent / 'db'
        assert result.run_root == root / 'runs'
        assert result.settings['SLURM_ACCOUNT'] == 'example-account'
        site(root, SLURM_ACCOUNT='CHANGE_ME')
        with pytest.raises(pc.ConfigError, match='SLURM_ACCOUNT'):
            load(layout, 'analysis')


def test_missing_project_config_never_falls_back(layout):
    root, alpine, _ = configured(layout)
    (alpine / 'site.env').write_bytes((root / 'config/site.env').read_bytes())
    (root / 'config/site.env').unlink()
    with pytest.raises(pc.ConfigError, match='configuration file'):
        load(layout, 'analysis')


@pytest.mark.parametrize('key,value,match', [
    ('DB_VERSION', 'v2', 'DB_VERSION'), ('PROFILE_VERSION', 'v2', 'PROFILE_VERSION'),
    ('PREPROCESS_VERSION', 'v2', 'PREPROCESS_VERSION'), ('DB_POLICY', 'overwrite', 'DB_POLICY'),
    ('NEXTFLOW_MODULE', 'nextflow/26.1', 'NEXTFLOW_MODULE'), ('NXF_VER', '26.1', 'NXF_VER'),
    ('SLURM_PARTITION', 'other', 'SLURM_PARTITION'), ('SLURM_ACCOUNT', '-option', 'SLURM_ACCOUNT'),
    ('CONTROLLER_CPUS', '0', 'CONTROLLER_CPUS'), ('CONTROLLER_MEM', '8M', 'CONTROLLER_MEM'),
    ('CONTROLLER_MEM', '251G', 'CONTROLLER_MEM'), ('CONTROLLER_TIME', '1-00:00:00', 'Controller cpu-long'),
    ('CONTROLLER_TIME', '7-01:00:00', 'Controller cpu-long'), ('CONTROLLER_TIME', '2-24:00:00', 'Controller cpu-long'),
    ('NEXTFLOW_BIN', '-option', 'NEXTFLOW_BIN'), ('DB_ROOT', 'relative', 'absolute'),
    ('DB_ROOT', '/tmp/../db', 'normalized'), ('DB_ROOT', '/tmp/db/v1', 'parent'),
])
def test_invalid_analysis_settings(layout, key, value, match):
    root, _, _ = configured(layout)
    site(root, **{key: value})
    with pytest.raises(pc.ConfigError, match=match):
        load(layout, 'analysis')


def test_no_science_changes_and_capture_exact_bytes(layout):
    root, _, _ = configured(layout)
    result = load(layout, 'analysis')
    assert set(result.analysis_files) == {'resources.json', 'preprocessing.json', 'profiling.yaml'}
    settings = result.site_bytes
    old = result.analysis_files['profiling.yaml']
    p = root / 'config/profiling.yaml'
    p.write_bytes(old.replace(b'coverage-threshold 50', b'coverage-threshold 40'))
    with pytest.raises(pc.ConfigError, match='Unsupported profiling'):
        load(layout, 'analysis')
    site(root, DB_POLICY='reuse-only')
    assert result.site_bytes == settings
    assert result.settings['DB_POLICY'] == 'auto'
    assert result.analysis_files['profiling.yaml'] == old
    with pytest.raises(TypeError):
        result.settings['DB_POLICY'] = 'reuse-only'
    p.write_bytes(old)
    pp = root / 'config/preprocessing.json'
    profile = json.loads(pp.read_bytes())
    profile['paired_adapter_detection'] = 1  # bool/int equality is insufficient
    pp.write_text(json.dumps(profile))
    with pytest.raises(pc.ConfigError, match='Unsupported preprocessing'):
        load(layout, 'analysis')


def test_resource_schema_and_controller_duration(layout):
    root, _, _ = configured(layout)
    p = root / 'config/resources.json'
    data = json.loads(p.read_bytes())
    data['analysis']['queue_size'] = 100
    data['analysis']['submit_rate_per_minute'] = 30
    data['analysis']['processes']['metaphlan']['max_forks'] = 30
    p.write_text(json.dumps(data))
    assert load(layout, 'analysis').analysis_files['resources.json'] == p.read_bytes()
    data['analysis']['processes']['humann']['time_minutes'] = 10080
    p.write_text(json.dumps(data))
    with pytest.raises(pc.ConfigError, match='shorter than controller'):
        load(layout, 'analysis')
    data['analysis']['queue_size'] = 200
    p.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='queue_size'):
        load(layout, 'analysis')


def test_read_only_missing_database_real_manager(layout):
    root, _, raw = configured(layout)
    result = load(layout, 'analysis')
    assert result.reference_status()['state'] == 'missing'
    assert result.reference_plan()['action'] == 'prepare'
    assert not result.db_root.exists()
    assert not list(result.run_root.iterdir())
    assert (raw / 'read.fastq.gz').read_bytes() == b'untouched synthetic bytes'
    site(root, DB_POLICY='reuse-only')
    result = load(layout, 'analysis')
    assert result.reference_status()['state'] == 'missing'
    with pytest.raises(pc.ConfigError, match='reuse-only'):
        result.reference_plan()
    assert not result.db_root.exists()


def test_empty_interrupted_unknown_database_real_manager(layout):
    root, alpine, _ = configured(layout)
    result = load(layout, 'db-prepare')
    manager = db.Manager(result.db_root, lock_dir=alpine / 'conf/references')
    manager.release.mkdir(parents=True)
    assert result.reference_plan()['action'] == 'prepare'
    manager.initialize()  # synthetic metadata only; no source files or builds
    assert result.reference_plan()['action'] == 'resume_preparation'
    site(root, DB_POLICY='reuse-only')
    with pytest.raises(pc.ConfigError, match='reuse-only'):
        load(layout, 'db-prepare').reference_plan()
    manager.manifest.unlink()  # fixture corruption only
    (manager.release / 'unknown').write_bytes(b'keep')
    with pytest.raises(db.DatabaseError, match='Unrecognized nonempty'):
        result.reference_plan()
    assert (manager.release / 'unknown').read_bytes() == b'keep'


def test_ready_reuse_policy_requires_no_write_permission(layout):
    root, _, _ = configured(layout)
    site(root, DB_POLICY='reuse-only')
    config = load(layout, 'analysis')
    status = {'state': 'ready', 'build_enabled': True}
    with patch.object(db.Manager, 'status', return_value=status), \
         patch.object(lp, 'writable_parent') as writable:
        assert config.reference_plan()['action'] == 'reuse'
        writable.assert_called_once_with(config.db_root, 'DB_ROOT', writable=False)


def test_db_status_does_not_require_raw_or_containers(layout):
    root, _, _ = layout
    site(root, DB_ROOT=root.parent / 'new-db')
    result = load(layout, 'db-status')
    assert result.reference_status()['state'] == 'missing'
    assert result.raw_root is None and not result.images
    assert not result.db_root.exists()


def test_container_status_and_verify_are_separate(layout):
    root, _, _ = configured(layout)
    result = load(layout, 'container-status')
    assert len(result.verify_images()) == 2
    result.images[0].write_bytes(b'corrupted fixture')
    with pytest.raises(lp.PreflightError, match='mismatch'):
        result.verify_images()
    result.images[0].unlink()
    assert load(layout, 'container-status').images == result.images
    with pytest.raises(pc.ConfigError, match='Missing container'):
        load(layout, 'analysis')


@pytest.mark.parametrize('key,target', [('DB_ROOT', 'raw'), ('READS_ROOT', 'project'),
                                      ('PROFILE_SIF', 'raw'), ('PREPROCESS_SIF', 'project')])
def test_protected_paths_reject_direct_overlap(layout, key, target):
    root, _, raw = configured(layout)
    path = raw if target == 'raw' else root
    if key.endswith('_SIF'):
        path = path / 'bad.sif'
    site(root, **{key: path})
    with pytest.raises(pc.ConfigError, match='overlaps protected'):
        load(layout, 'analysis')


def test_aliases_preserve_logical_path_and_detect_overlap(layout):
    root, _, raw = configured(layout)
    actual = root.parent / 'user@domain'
    actual.mkdir()
    alias = root.parent / 'safe'
    alias.symlink_to(actual, target_is_directory=True)
    site(root, DB_ROOT=alias / 'db')
    assert load(layout, 'analysis').db_root == alias / 'db'
    raw_alias = root.parent / 'raw-alias'
    raw_alias.symlink_to(raw, target_is_directory=True)
    site(root, DB_ROOT=raw_alias / 'db')
    with pytest.raises(pc.ConfigError, match='overlaps protected'):
        load(layout, 'analysis')


def test_invalid_marker_symlink_and_hardlinked_config(layout):
    root, _, _ = configured(layout)
    marker = root / 'project.json'
    marker.write_text('{"schema_version":true}')
    with pytest.raises(pc.ConfigError, match='marker'):
        load(layout, 'samples')
    marker.write_text('{"schema_version":1}')
    p = root / 'config/site.env'
    linked = root.parent / 'site-backup'
    os.link(p, linked)
    with pytest.raises(pc.ConfigError, match='independent regular'):
        load(layout, 'samples')
    linked.unlink()
    runs = root / 'runs'
    runs.rmdir()
    runs.symlink_to(root.parent / 'raw', target_is_directory=True)
    with pytest.raises(pc.ConfigError, match='non-symlink'):
        load(layout, 'analysis')


def test_two_projects_share_database_and_images_not_runs(layout):
    root, alpine, _ = configured(layout)
    second = pi.initialize(root.parent / 'second', alpine)
    shutil.copyfile(root / 'config/site.env', second / 'config/site.env')
    a, b = load(layout, 'analysis'), pc.load_project(second, 'analysis', alpine)
    assert a.db_root == b.db_root and a.images == b.images
    assert a.run_root != b.run_root and a.samplesheets != b.samplesheets
    assert a.reference_plan()['action'] == b.reference_plan()['action'] == 'prepare'


def test_real_sealed_reference_reuse_and_corruption(layout):
    root, alpine, _ = configured(layout)
    # Use the actual manager and a one-component fixture lock. No internet,
    # real database content, SIF execution or changes to the shipped lock.
    source = b'toy-source'
    lock = {'schema_version': 1, 'reference_version': 'v1', 'build_enabled': True,
            'software': {'bowtie2': '2.5.5'}, 'components': {'toy': {
                'path': 'toy', 'version': 'toy-v1', 'required': ['index.bin'],
                'sources': [{'name': 'source.txt', 'url': 'https://example.invalid/source.txt',
                             'verification': 'pinned_sha256', 'sha256': hashlib.sha256(source).hexdigest()}],
                'validation_checks': ['toy_alignment']}}}
    (alpine / 'conf/references/v1.yaml').write_text(json.dumps(lock))
    cfg = load(layout, 'analysis')
    manager = db.Manager(cfg.db_root, lock_dir=alpine / 'conf/references')
    assert cfg.reference_plan()['action'] == 'prepare'
    builder = '''import os,json,pathlib
p=pathlib.Path(os.environ['REFERENCE_STAGE'])
(p/'data/index.bin').write_bytes(b'toy-index')
(p/'sources/source.txt').write_bytes(b'toy-source')
(p/'validation.json').write_text(json.dumps({'component':'toy','lock_sha256':os.environ['REFERENCE_LOCK_SHA256'],'software':{'bowtie2':'2.5.5'},'container_sha256':'a'*64,'checks':{'toy_alignment':True}}))
'''
    manager.build_component('toy', [sys.executable, '-c', builder])
    ready = manager.finalize()
    site(root, DB_POLICY='reuse-only')
    cfg = load(layout, 'analysis')
    before = {str(p): p.stat().st_mtime_ns for p in cfg.db_root.rglob('*')}
    with patch.object(Path, 'mkdir', side_effect=AssertionError('unexpected write')):
        plan = cfg.reference_plan()
    assert plan['action'] == 'reuse'
    assert plan['reference']['manifest_sha256'] == ready['manifest_sha256']
    assert {str(p): p.stat().st_mtime_ns for p in cfg.db_root.rglob('*')} == before
    index = next(manager.target('toy').rglob('index.bin'))
    index.write_bytes(b'tampered-longer')
    with pytest.raises(db.DatabaseError):
        cfg.reference_plan()
