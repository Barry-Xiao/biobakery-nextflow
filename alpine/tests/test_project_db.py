"""Reference-only submission: real manager, synthetic Slurm and reference outputs."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from test_project_runtime import engine
from test_analysis_run import BUILDER
from test_project_config import site
import project_db as pdb
import project_config as pc

BASE = Path(__file__).absolute().parents[1]


def test_snapshot_and_policy(engine):
    c, root = engine
    site(root, DB_POLICY='reuse-only')
    with pytest.raises(pc.ConfigError, match='reuse-only'):
        pdb.create(root, c.here)
    assert not c.m.root.exists() and not list((root/'runs').iterdir())
    site(root, DB_POLICY='auto')
    run = pdb.create(root, c.here)
    assert run.parent == root/'runs/infrastructure'
    assert not c.m.root.exists()
    assert not (run/'samplesheet.csv').exists()
    (root/'config/site.env').write_text('invalid shell (')
    assert pdb.verify(run, c.here)['action'] == 'prepare'
    (run/'settings.env').write_text('exit 99')
    with pytest.raises(pc.ConfigError, match='Changed snapshot'):
        pdb.verify(run, c.here)


def test_ready_no_job_no_writes(engine):
    c, root = engine
    for name in c.m.components:
        c.m.build_component(name, [sys.executable, '-c', BUILDER])
    c.m.finalize()
    site(root, DB_POLICY='reuse-only')
    before = c.m.status(full=True)
    assert pdb.create(root, c.here) is None
    assert not list((root/'runs').iterdir())
    assert c.m.status(full=True) == before


def test_refuses_linked_infrastructure_parent(engine):
    c, root = engine
    (root/'runs/infrastructure').symlink_to(c.raw, target_is_directory=True)
    before = c.read.read_bytes()
    with pytest.raises(pc.ConfigError, match='non-symlink'):
        pdb.create(root, c.here)
    assert c.read.read_bytes() == before and list(c.raw.iterdir()) == [c.read]


@pytest.mark.parametrize('failure', [False, True])
def test_reference_only_controller(engine, failure):
    c, root = engine
    shutil.copyfile(BASE/'project_db.sh', c.here/'project_db.sh')
    env, log = c.shell_fixture()
    (c.here/'site.env').write_text('invalid legacy (')
    # Submission changes live configuration after capture; controller must ignore it.
    sbatch = c.base/'tools/sbatch'
    sbatch.write_text(sbatch.read_text().replace('args=("$@");',
        'printf "invalid live config\\n" > '+str(root/'config/site.env')+'; args=("$@");'))
    if failure:
        nf = c.base/'tools/nextflow'
        nf.write_text(nf.read_text().replace("assert 'reference-acquire.config' in args[args.index('-C')+1]", 'sys.exit(7)'))
    before = c.read.read_bytes()
    out = subprocess.run(['bash', str(c.here/'project_db.sh'), str(root)], env=env, text=True, capture_output=True)
    assert out.returncode == (7 if failure else 0), out.stdout+'\n'+out.stderr
    run = next((root/'runs/infrastructure').iterdir())
    assert (run/'controller.exit').read_text().strip() == str(out.returncode)
    assert log.read_text().splitlines() == (['acquire_reference_sources.nf'] if failure else
        ['acquire_reference_sources.nf', 'prepare_reference_databases.nf'])
    assert not (run/'samplesheet.csv').exists() and not (root/'runs/analysis').exists()
    assert c.read.read_bytes() == before
    if failure:
        assert not (run/'ready-status.json').exists()
    else:
        assert json.loads((run/'ready-status.json').read_text())['state'] == 'ready'
        assert 'REFERENCE_PREPARATION_PASSED' in out.stdout
        assert c.m.status(full=True)['state'] == 'ready'


def test_public_dispatch(engine, monkeypatch):
    import project_cli as cli
    from types import SimpleNamespace
    c, root = engine
    calls = []
    def run(args):
        calls.append(args)
        return SimpleNamespace(returncode=7)
    monkeypatch.setattr(cli.subprocess, 'run', run)
    assert cli.main(['--project', str(root), 'db', 'prepare'], c.here) == 7
    assert calls == [['bash', str(c.here/'project_db.sh'), str(root)]]
