"""Project submission/queued controller contracts using synthetic fixtures only."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import test_analysis_run as engine_fixture
from test_analysis_run import BUILDER
from test_project_config import site, fixture_releases
import analysis_execution as ex
import analysis_run as ar
import database_manager as db
import launcher_preflight as lp
import project_config as pc
import project_init as pi
import project_run as launch
import project_runtime as pr
import sample_import as imp
import run_retention as rr

BASE = Path(__file__).absolute().parents[1]


@pytest.fixture
def engine():
    case = engine_fixture.PilotTests()
    case.setUp()
    try:
        for template in (*pi.TEMPLATES.values(), 'project-README.md'):
            shutil.copyfile(BASE/'conf'/template,case.here/'conf'/template)
        root = pi.initialize(case.base/'project',case.here)
        qc = case.base/'qc.sif'
        qc.write_bytes(b'qc')
        Path(str(qc)+'.sha256').write_text(hashlib.sha256(b'qc').hexdigest()+'  qc.sif\n')
        site(root, READS_ROOT=case.raw, READ_TYPE='single', DB_ROOT=case.env['DB_ROOT'],
             SLURM_ACCOUNT='test', PROFILE_SIF=case.image, PREPROCESS_SIF=qc)
        fixture_releases(case.here, case.image, qc)
        shutil.copyfile(case.sheet,root/'samplesheets/cohort.csv')
        # Synthetic repo contains exactly the scripts used by the production path.
        shutil.copytree(BASE/'bin',case.here/'bin',ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copyfile(BASE/'project_run.sh',case.here/'project_run.sh')
        subprocess.run(['git','-C',str(case.repo),'add','.'],check=True)
        subprocess.run(['git','-C',str(case.repo),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','project fixture'],check=True)
        yield case, root
    finally:
        case.doCleanups()


def create(engine, **kwargs):
    case, root = engine
    return launch.create(root,'cohort.csv',alpine=case.here,**kwargs)


@pytest.mark.parametrize('legacy',[None,'invalid shell (\n','DB_ROOT=/wrong\n'])
def test_project_snapshot_exact_bytes_and_no_legacy(engine,monkeypatch,legacy):
    c, root = engine
    if legacy is not None: (c.here/'site.env').write_text(legacy)
    monkeypatch.setenv('RUN_ROOT','/wrong'); monkeypatch.setenv('DB_ROOT','/wrong')
    p = root/'config/preprocessing.json'
    p.write_bytes(p.read_bytes()+b'\n')
    resource = root/'config/resources.json'
    resource.write_bytes(resource.read_bytes()+b'\n')
    cfg = pc.load_project(root,'analysis',c.here)
    run = create(engine,name='benchmark')
    identity = ar.verify(run,c.here)
    assert identity['project']==str(root) and identity['mode']=='analysis'
    assert run.parent==root/'runs/analysis'
    assert (run/ar.PROJECT_SITE).read_bytes()==cfg.site_bytes
    assert (run/'resources.json').read_bytes()==resource.read_bytes()
    assert (run/'preprocessing-pilot.json').read_bytes()==p.read_bytes()
    assert (run/'functional-pilot.yaml').read_bytes()==cfg.analysis_files['profiling.yaml']
    settings=pr.runtime_settings(cfg.settings,root,cfg.analysis_files['resources.json'])
    assert settings['BIND_ROOTS']=='' and settings['QUEUE_SIZE']==str(json.loads(resource.read_bytes())['analysis']['queue_size'])
    # Changes after submission must not be read, even malformed or missing files.
    (root/'config/site.env').write_text('malformed (\n')
    resource.unlink(); p.unlink()
    assert ex.startup(run,c.here)==identity
    ex.site_paths(run,c.here,settings)
    assert ar.inspect_run_site(run,c.here,settings)['action']=='prepare'
    assert imp.managed(run) and rr.snapshot(run)[0]==['s']
    assert not c.m.root.exists() and c.read.read_text()=='@r\nA\n+\nI\n'
    with pytest.raises(lp.PreflightError,match='Effective project runtime settings'):
        ex.site_paths(run,c.here,dict(settings,DB_ROOT='/wrong'))
    (run/ar.PROJECT_SITE).write_bytes(b'tampered')
    with pytest.raises(lp.PreflightError,match='Run input changed'):
        ex.startup(run,c.here)


def test_project_policy_and_missing_reference(engine):
    c,root=engine
    site(root,DB_POLICY='reuse-only')
    with pytest.raises(lp.PreflightError,match='reuse-only'):
        create(engine)
    assert not c.m.root.exists() and not list((root/'runs').iterdir())
    site(root,DB_POLICY='auto')
    run=create(engine,plan_only=True)
    assert ar.verify(run,c.here)['mode']=='analysis_plan'
    assert json.loads((run/'initial-status.json').read_text())['action']=='prepare'
    assert not c.m.root.exists()
    with pytest.raises(ValueError,match='Only executable analysis'):
        ex.startup(run,c.here)


def test_project_refuses_wrong_sheet_or_linked_analysis_parent(engine):
    c,root=engine
    with pytest.raises(lp.PreflightError,match='CSV filename'):
        launch.create(root,str(c.sheet),alpine=c.here)
    link=root/'runs/analysis'; link.symlink_to(c.raw,target_is_directory=True)
    before=c.read.read_bytes()
    with pytest.raises((lp.PreflightError,pc.ConfigError),match='non-symlink|overlap'):
        create(engine)
    assert c.read.read_bytes()==before and list(c.raw.iterdir())==[c.read]


def test_ready_reference_changed_while_queued(engine):
    c,root=engine
    for n in c.m.components: c.m.build_component(n,[sys.executable,'-c',BUILDER])
    c.m.finalize()
    site(root,DB_POLICY='reuse-only')
    run=create(engine)
    cfg=pc.load_project(root,'analysis',c.here)
    settings=pr.runtime_settings(cfg.settings,root,cfg.analysis_files['resources.json'])
    assert ar.inspect_run_site(run,c.here,settings)['action']=='reuse'
    # Remove only the synthetic release from its configured path.
    c.m.root.rename(c.base/'fixture-moved-db')
    site(root,DB_POLICY='auto')
    with pytest.raises(lp.PreflightError,match='reuse-only'):
        ar.inspect_run_site(run,c.here,settings)
    assert not c.m.root.exists()


@pytest.mark.parametrize('ready',[False,True])
def test_project_shell_plan_no_submission(engine,ready):
    c,root=engine
    if ready:
        for n in c.m.components: c.m.build_component(n,[sys.executable,'-c',BUILDER])
        c.m.finalize()
    env,log=c.shell_fixture()
    (c.here/'site.env').write_text('invalid shell (\n')
    env.update(DB_ROOT='/wrong',RUN_ROOT='/wrong')
    command=['bash',str(c.here/'project_run.sh'),'--project',str(root),'--input','cohort.csv','--plan-only']
    out=subprocess.run(command,env=env,text=True,capture_output=True)
    assert out.returncode==0,out.stderr+'\n'+out.stdout
    assert 'ANALYSIS_PLAN_ONLY_COMPLETED' in out.stdout
    assert ('ANALYSIS_PLAN_CONFIGS_PASSED' if ready else 'ANALYSIS_PLAN_CONFIGS_DEFERRED') in out.stdout
    assert not log.exists() and c.m.root.exists()==ready


@pytest.mark.parametrize('ready',[False,True])
def test_project_controller_reference_route_uses_snapshot(engine,ready):
    c,root=engine
    if ready:
        for n in c.m.components: c.m.build_component(n,[sys.executable,'-c',BUILDER])
        c.m.finalize()
        site(root,DB_POLICY='reuse-only')
    env,log=c.shell_fixture(fail_probe=True)
    (c.here/'site.env').write_text('invalid shell (\n')
    env.update(DB_ROOT='/wrong',RUN_ROOT='/wrong')
    # Modify live config at submission, then start the real controller shell.
    sbatch=c.base/'tools/sbatch'
    original=sbatch.read_text()
    sbatch.write_text(original.replace('args=("$@");', 'printf "invalid live config\\n" > '+str(root/'config/site.env')+'; args=("$@");'))
    out=subprocess.run(['bash',str(c.here/'project_run.sh'),'--project',str(root),'--input','cohort.csv'],env=env,text=True,capture_output=True)
    # The probe is deliberately failed after synthetic DB acquisition/sealing.
    assert out.returncode==7,out.stderr+'\n'+out.stdout
    run=next((root/'runs/analysis').iterdir())
    assert (run/'controller.exit').read_text().strip()=='7'
    assert log.read_text().splitlines()==(['probe_pilot_mounts.nf'] if ready else ['acquire_reference_sources.nf','prepare_reference_databases.nf','probe_pilot_mounts.nf'])
    assert c.m.status()['state']=='ready'
    assert not (run/'cleanup-started.json').exists()
    assert (root/'config/site.env').read_text()=='invalid live config\n'
    assert c.read.read_text()=='@r\nA\n+\nI\n'
