"""No network or installer needed for these entry point regression tests."""
import os
from pathlib import Path
import sys
import shutil
import subprocess

import pytest
from fixture_paths import safe_temporary_directory
from test_project_runtime import engine

sys.path.insert(0, str(Path(__file__).absolute().parents[1]))
import biobakery_alpine_entry as entry


@pytest.fixture
def safe_tmp():
    with safe_temporary_directory() as path:
        yield Path(path)


def checkout(root):
    alpine = root / 'alpine'
    (alpine / 'bin').mkdir(parents=True)
    (root / '.git').mkdir()
    for p in (root / 'main.nf', alpine / 'biobakery-alpine',
              alpine / 'bin/project_cli.py', alpine / 'biobakery_alpine_entry.py'):
        p.touch()
    return alpine


def test_checkout_and_dispatch(safe_tmp, monkeypatch):
    alpine = checkout(safe_tmp / 'repo')
    monkeypatch.setattr(entry, '__file__', str(alpine / 'biobakery_alpine_entry.py'))
    monkeypatch.setattr(sys, 'argv', ['biobakery-alpine', '--project', '/a/b', 'status'])
    seen = []
    monkeypatch.setattr(os, 'execv', lambda path, argv: seen.append((path, argv)))
    entry.main()
    assert seen == [('/bin/bash', ['bash', str(alpine / 'biobakery-alpine'), '--project', '/a/b', 'status'])]


def test_access_alias_verified(safe_tmp):
    alpine = checkout(safe_tmp / 'name@xsede.org' / 'repo')
    (safe_tmp / '.xsede.org').mkdir()
    (safe_tmp / '.xsede.org/name').symlink_to(safe_tmp / 'name@xsede.org', target_is_directory=True)
    expected = safe_tmp / '.xsede.org/name/repo/alpine'
    assert entry.checkout_alpine(alpine / 'biobakery_alpine_entry.py') == expected
    assert entry.checkout_alpine(expected / 'biobakery_alpine_entry.py') == expected


def test_access_alias_not_same_checkout_refused(safe_tmp):
    alpine = checkout(safe_tmp / 'name@xsede.org' / 'repo')
    checkout(safe_tmp / '.xsede.org/name/repo')
    with pytest.raises(ValueError, match='verified'):
        entry.checkout_alpine(alpine / 'biobakery_alpine_entry.py')


def test_missing_checkout_refused(safe_tmp):
    with pytest.raises(ValueError, match='editable workflow checkout'):
        entry.checkout_alpine(safe_tmp / 'site-packages/biobakery_alpine_entry.py')


def test_dispatch_error(safe_tmp, monkeypatch, capsys):
    monkeypatch.setattr(entry, '__file__', str(safe_tmp / 'missing.py'))
    assert entry.main() == 2
    assert 'ERROR:' in capsys.readouterr().err


def test_alias_script_status_and_plan(engine):
    case, root = engine
    base = Path(__file__).absolute().parents[1]
    shutil.copy2(base / 'biobakery-alpine', case.here / 'biobakery-alpine')
    env, log = case.shell_fixture()
    canonical = case.base / 'name@xsede.org'
    canonical.mkdir()
    case.repo.rename(canonical / 'repo')
    alias = case.base / '.xsede.org'
    alias.mkdir()
    (alias / 'name').symlink_to(canonical, target_is_directory=True)
    command = alias / 'name/repo/alpine/biobakery-alpine'
    env['PWD'] = str(root)
    status = subprocess.run(['bash', str(command), 'status'], cwd=root, env=env,
                            text=True, capture_output=True)
    assert status.returncode == 0, status.stderr
    out = subprocess.run(['bash', str(command), 'run', '--input', 'cohort.csv',
                          '--plan-only'], cwd=root, env=env,
                         text=True, capture_output=True)
    assert out.returncode == 0, out.stderr + out.stdout
    assert 'ANALYSIS_PLAN_ONLY_COMPLETED' in out.stdout
    assert not log.exists() and not case.m.root.exists()
    assert case.read.read_text() == '@r\nA\n+\nI\n'
