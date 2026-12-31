"""Public command contracts; no real Slurm jobs or scientific tool execution."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest
from test_project_config import layout, configured, site
from test_project_runtime import engine
import project_cli as cli

BASE = Path(__file__).absolute().parents[1]


def invoke(layout, *args):
    root, alpine, _ = layout
    return cli.main(['--project', str(root), *args], alpine)


def test_init_and_help_without_project(layout, capsys):
    root, alpine, _ = layout
    with pytest.raises(SystemExit) as e:
        cli.main(['--help'], alpine)
    assert e.value.code == 0
    assert 'biobakery-alpine' in capsys.readouterr().out
    assert cli.main(['init', str(root.parent/'second')], alpine) == 0
    assert (root.parent/'second/project.json').is_file()
    assert cli.main(['init', str(root)], alpine) == 2


def test_discovery_and_explicit_scope(layout, monkeypatch):
    root, alpine, _ = layout
    monkeypatch.chdir(root/'samplesheets')
    assert cli.project_root(None) == root
    assert cli.main(['status'], alpine) == 0
    assert cli.main(['status', '--project', str(root)], alpine) == 0
    assert cli.main(['--project', str(root), 'status'], alpine) == 0
    (root/'samplesheets/project.json').write_text('{}')
    assert cli.main(['status'], alpine) == 2  # never fall back past a bad marker
    assert cli.main(['status', '--project', str(root)], alpine) == 0


def test_no_project(layout, monkeypatch, capsys):
    root, alpine, _ = layout
    monkeypatch.chdir(root.parent)
    assert cli.main(['status'], alpine) == 2
    assert 'No project found' in capsys.readouterr().err


def test_samples_pilot_offline_no_overwrite(layout, monkeypatch):
    root, alpine, raw = layout
    site(root, READS_ROOT=raw, READ_TYPE='single')
    for i in range(1, 7):
        (raw/f's{i}.fq.gz').write_bytes(b'x'*i)
    before = {p.name:p.read_bytes() for p in raw.iterdir()}
    (alpine/'site.env').write_text('invalid shell syntax (')
    monkeypatch.setenv('READS_ROOT', '/wrong')
    assert invoke(layout, 'samples') == 0
    cohort = root/'samplesheets/full_cohort.csv'
    initial = cohort.read_bytes()
    assert invoke(layout, 'samples') == 2
    assert cohort.read_bytes() == initial
    assert invoke(layout, 'pilot', '--count', '5') == 0
    report = root/'samplesheets/benchmark.selection.json'
    selection = json.loads(report.read_text())
    assert selection['selected_count'] == 5 and selection['cohort_size'] == 7
    assert selection['depth_metric'] == 'compressed_fastq_bytes'
    assert invoke(layout, 'pilot') == 2
    assert {p.name:p.read_bytes() for p in raw.iterdir()} == before
    assert not list((root/'runs').iterdir())


@pytest.mark.parametrize('name', ['../escape.csv','/tmp/escape.csv','a/b.csv','x.json','.hidden.csv'])
def test_output_traversal(layout, name):
    root, _, raw = layout
    site(root, READS_ROOT=raw, READ_TYPE='single')
    assert invoke(layout, 'samples', '--output', name) == 2
    assert not list((root/'samplesheets').iterdir())


def test_symlink_fastq_outside_root(layout):
    root, _, raw = layout
    site(root, READS_ROOT=raw, READ_TYPE='single')
    outside = root.parent/'outside.fq.gz'
    outside.write_bytes(b'original')
    (raw/'linked.fq.gz').symlink_to(outside)
    assert invoke(layout, 'samples') == 2
    assert outside.read_bytes() == b'original'
    assert not list((root/'samplesheets').iterdir())


def test_pilot_depth_and_sheet_symlinks(layout):
    root, _, raw = layout
    site(root, READS_ROOT=raw, READ_TYPE='single')
    assert invoke(layout, 'samples') == 0
    directory = root/'samplesheets'
    (directory/'depth.csv').write_text('sample,raw_reads\nread,42\n')
    assert invoke(layout, 'pilot','--count','1','--depth-csv','depth.csv') == 0
    assert json.loads((directory/'benchmark.selection.json').read_text())['depth_metric']=='raw_reads'
    (directory/'linked.csv').symlink_to(directory/'full_cohort.csv')
    assert invoke(layout, 'pilot','--input','linked.csv','--output','other.csv') == 2
    assert invoke(layout, 'pilot','--depth-csv','../outside.csv','--output','other.csv') == 2


def test_db_container_status_and_check(layout, capsys):
    root, alpine, raw = configured(layout)
    assert invoke(layout, 'db', 'status') == 0
    assert json.loads(capsys.readouterr().out)['state'] == 'missing'
    assert invoke(layout, 'db', 'status', '--full') == 0
    assert json.loads(capsys.readouterr().out)['state'] == 'missing'
    assert invoke(layout, 'container', 'status') == 0
    assert json.loads(capsys.readouterr().out)['validation'] == 'approved_image_sha256'
    site(root, READ_TYPE='single')
    assert invoke(layout, 'samples') == 0
    assert invoke(layout, 'check', '--input','full_cohort.csv') == 0
    assert 'PROJECT_CHECK_PASSED' in capsys.readouterr().out
    assert not (root.parent/'db').exists()
    site(root, DB_POLICY='reuse-only')
    assert invoke(layout, 'check') == 2
    assert 'reuse-only' in capsys.readouterr().err
    assert not (root.parent/'db').exists()
    assert not list((root/'runs').iterdir())


def test_run_argument_dispatch(layout, monkeypatch):
    root, alpine, _ = layout
    seen = []
    def fake(command):
        seen.append(command)
        return subprocess.CompletedProcess(command, 7)
    monkeypatch.setattr(cli.subprocess, 'run', fake)
    assert invoke(layout, 'run','--input','benchmark.csv','--name','bench','--no-reuse') == 7
    assert seen == [['bash', str(alpine/'project_run.sh'), '--project',str(root), '--input','benchmark.csv','--run-name','bench','--no-reuse']]
    assert invoke(layout, 'run','--input','../benchmark.csv') == 2
    assert len(seen)==1


def test_status_independent_of_live_config_and_git(layout, capsys):
    root, _, _ = layout
    run = root/'runs/analysis/example'
    run.mkdir(parents=True)
    (run/'run-identity.json').write_text(json.dumps({'project':str(root),'mode':'analysis'}))
    (root/'config/site.env').unlink()
    assert invoke(layout,'status') == 0
    assert 'not_started_or_queued' in capsys.readouterr().out
    (run/'controller.started').touch()
    assert invoke(layout,'status','--run','example') == 0
    assert 'controller_started_no_exit' in capsys.readouterr().out
    (run/'controller.exit').write_text('0\n')
    assert invoke(layout,'status') == 0
    assert 'inconsistent_exit' in capsys.readouterr().out
    (run/'results/cohort').mkdir(parents=True)
    (run/'results/cohort/COHORT_COMPLETE').touch()
    (run/'cleanup-complete.json').touch()
    assert invoke(layout,'status') == 0
    assert 'complete_recorded' in capsys.readouterr().out
    (run/'controller.exit').write_text('2\n')
    assert invoke(layout,'status') == 0
    assert '"state": "failed"' in capsys.readouterr().out
    assert invoke(layout,'status','--run','../example') == 2
    (run/'controller.exit').unlink()
    (run/'controller.exit').symlink_to(root/'project.json')
    assert invoke(layout,'status') == 2


def test_status_rejects_other_project(layout):
    root, _, _ = layout
    run = root/'runs/analysis/example'
    run.mkdir(parents=True)
    (run/'run-identity.json').write_text(json.dumps({'project':'/other','mode':'analysis'}))
    assert invoke(layout,'status') == 2


@pytest.mark.parametrize('plan_only', [True, False])
def test_public_wrapper_route(engine, plan_only):
    case, root = engine
    # Exercise actual PATH entrypoint and shell launcher, not only dispatch mocks.
    shutil.copy2(BASE/'biobakery-alpine',case.here/'biobakery-alpine')
    subprocess.run(['git','-C',str(case.repo),'add','alpine/biobakery-alpine'],check=True)
    subprocess.run(['git','-C',str(case.repo),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','CLI fixture'],check=True)
    env, log = case.shell_fixture(fail_probe=True)
    (case.here/'site.env').write_text('invalid shell (\n')
    env.update(PATH=str(case.here)+':'+env['PATH'], DB_ROOT='/wrong', RUN_ROOT='/wrong', PWD=str(root))
    command = ['biobakery-alpine','run','--input','cohort.csv','--name','cli']
    if plan_only:
        command.append('--plan-only')
    result = subprocess.run(command,cwd=root,env=env,text=True,capture_output=True)
    assert result.returncode==(0 if plan_only else 7),result.stderr+'\n'+result.stdout
    if plan_only:
        assert 'ANALYSIS_PLAN_ONLY_COMPLETED' in result.stdout
        assert 'ANALYSIS_PLAN_CONFIGS_DEFERRED' in result.stdout
        assert not log.exists() and not case.m.root.exists()
    else:
        assert case.m.status()['state']=='ready'
        assert log.read_text().splitlines()==['acquire_reference_sources.nf','prepare_reference_databases.nf','probe_pilot_mounts.nf']
    assert case.read.read_text()=='@r\nA\n+\nI\n'
    result = subprocess.run(['biobakery-alpine','status'],cwd=root,env=env,text=True,capture_output=True)
    assert result.returncode==0,result.stderr
    assert ('plan_only' if plan_only else 'failed') in result.stdout
