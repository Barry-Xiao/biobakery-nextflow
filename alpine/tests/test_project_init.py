"""Project scaffolding is offline and independent of legacy configuration."""
import json
from pathlib import Path
import os
import shutil
import sys
import unittest
from unittest.mock import patch

from fixture_paths import safe_temporary_directory

BASE = Path(__file__).absolute().parents[1]
sys.path.insert(0, str(BASE / 'bin'))
import analysis_resources
import project_init as pi


class ProjectInitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(safe_temporary_directory()) if hasattr(self, 'enterContext') else None
        if self.tmp is None:  # Python 3.9 compatibility
            cm = safe_temporary_directory()
            self.tmp = cm.__enter__()
            self.addCleanup(cm.__exit__, None, None, None)
        self.root = Path(self.tmp)
        self.alpine = self.root / 'repo' / 'alpine'
        conf = self.alpine / 'conf'
        conf.mkdir(parents=True)
        for name in (*pi.TEMPLATES.values(), 'project-README.md'):
            shutil.copyfile(BASE / 'conf' / name, conf / name)
        self.project = self.root / 'project'

    def initialize(self, path=None):
        return pi.initialize(self.project if path is None else path, self.alpine)

    def test_offline_exact_default_templates(self):
        self.assertEqual(self.initialize(), self.project)
        self.assertEqual({p.name for p in self.project.iterdir()},
                         {'config', 'samplesheets', 'runs', 'README.md', 'project.json'})
        for name, source in pi.TEMPLATES.items():
            dest = self.project / 'config' / name
            self.assertEqual(dest.read_bytes(), (BASE / 'conf' / source).read_bytes())
            self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads((self.project / 'project.json').read_text()), {'schema_version': 1})
        self.assertEqual(list((self.project / 'runs').iterdir()), [])
        self.assertEqual(list((self.project / 'samplesheets').iterdir()), [])
        analysis_resources.load(self.project / 'config' / 'resources.json')
        self.assertFalse((self.alpine / 'site.env').exists())

    def test_legacy_config_not_read_even_if_invalid(self):
        for i, contents in enumerate(('RUN_ROOT=/wrong\n', '$(exit 99)\n', 'invalid shell syntax (\n')):
            legacy = self.alpine / 'site.env'
            legacy.write_text(contents)
            dest = self.root / f'project{i}'
            original = Path.read_bytes
            def guarded_read(path):
                if path == legacy:
                    raise AssertionError('Legacy site.env read')
                return original(path)
            with patch.object(Path, 'read_bytes', guarded_read):
                self.initialize(dest)
            self.assertEqual(legacy.read_text(), contents)
            self.assertEqual((dest / 'config/site.env').read_bytes(),
                             (BASE / 'conf/site.env.example').read_bytes())

    def test_existing_empty_project_and_reinit_refusal(self):
        self.project.mkdir()
        self.initialize()
        settings = self.project / 'config/site.env'
        settings.write_text('user changes\n')
        with self.assertRaisesRegex(ValueError, 'new or empty'):
            self.initialize()
        self.assertEqual(settings.read_text(), 'user changes\n')

    def test_nonempty_existing_directory_untouched(self):
        self.project.mkdir()
        raw = self.project / 'reads.fastq.gz'
        raw.write_bytes(b'original bytes')
        with self.assertRaisesRegex(ValueError, 'new or empty'):
            self.initialize()
        self.assertEqual(list(self.project.iterdir()), [raw])
        self.assertEqual(raw.read_bytes(), b'original bytes')

    def test_overlap_and_symlink_refusal(self):
        for path in (self.alpine.parent, self.alpine / 'project', self.root):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'separate'):
                self.initialize(path)
        other = self.root / 'other'
        other.mkdir()
        self.project.symlink_to(other, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.initialize()
        self.assertEqual(list(other.iterdir()), [])

    def test_bad_path_and_missing_parent(self):
        for name in ('bad@name', 'bad space', 'bad:colon', 'bad,comma'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, '@-free'):
                self.initialize(self.root / name)
        with self.assertRaisesRegex(ValueError, 'parent'):
            self.initialize(self.root / 'missing' / 'project')
        self.assertFalse((self.root / 'missing').exists())

    def test_missing_template_does_not_create_project(self):
        (self.alpine / 'conf' / 'functional-pilot.yaml').unlink()
        with self.assertRaises(FileNotFoundError):
            self.initialize()
        self.assertFalse(self.project.exists())

    def test_interrupted_init_no_completion_marker_or_overwrite(self):
        original = pi.write_new
        def fail(path, content):
            if path.name == 'resources.json':
                raise OSError('simulated write failure')
            original(path, content)
        with patch.object(pi, 'write_new', fail), self.assertRaises(OSError):
            self.initialize()
        self.assertFalse((self.project / 'project.json').exists())
        settings = self.project / 'config/site.env'
        self.assertTrue(settings.is_file())
        before = settings.read_bytes()
        with self.assertRaisesRegex(ValueError, 'new or empty'):
            self.initialize()
        self.assertEqual(settings.read_bytes(), before)

    def test_two_independent_projects(self):
        self.initialize()
        second = self.initialize(self.root / 'second')
        (self.project / 'config/site.env').write_text('different settings\n')
        self.assertEqual((second / 'config/site.env').read_bytes(),
                         (BASE / 'conf/site.env.example').read_bytes())
        self.assertNotEqual((self.project / 'runs').stat().st_ino, (second / 'runs').stat().st_ino)

    def test_template_keys_and_policy_options(self):
        text = (BASE / 'conf/site.env.example').read_text()
        settings = dict(line.split('=', 1) for line in text.splitlines()
                        if line and not line.startswith('#'))
        self.assertEqual(set(settings), {'READS_ROOT', 'READ_TYPE', 'DB_ROOT',
            'DB_VERSION', 'DB_POLICY', 'PROFILE_VERSION', 'PROFILE_SIF',
            'PREPROCESS_VERSION', 'PREPROCESS_SIF', 'SLURM_ACCOUNT',
            'SLURM_PARTITION', 'SLURM_QOS', 'SLURM_LONG_QOS', 'CONTROLLER_TIME',
            'CONTROLLER_CPUS', 'CONTROLLER_MEM', 'NEXTFLOW_MODULE', 'NXF_VER', 'NEXTFLOW_BIN'})
        self.assertEqual(settings['DB_POLICY'], 'auto')
        self.assertEqual(settings['READ_TYPE'], 'CHANGE_ME')
        self.assertEqual(settings['SLURM_ACCOUNT'], 'CHANGE_ME')
        self.assertIn('reuse-only', text)
        self.assertIn('paired', text)
        self.assertIn('single', text)
