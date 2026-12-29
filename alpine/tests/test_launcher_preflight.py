"""006C-1: real tiny manager fixtures and mocked host tools; no Slurm/downloads."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from fixture_paths import safe_temporary_directory
import unittest
from unittest.mock import Mock

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / 'bin'))
import launcher_preflight as lp
from test_database_manager import BUILDER


class ReferenceRoutingTests(unittest.TestCase):
    def setUp(self):
        temp = safe_temporary_directory(); self.addCleanup(temp.cleanup)
        self.base = Path(temp.name); self.root = self.base / 'db'
        locks = self.base / 'locks'; locks.mkdir()
        self.lock = {'schema_version': 1, 'reference_version': 'v1', 'build_enabled': True,
                     'software': {'bowtie2': '2.5.5'}, 'components': {'alpha': {
                         'path': 'references/alpha', 'version': 'toy', 'required': ['index.bin'],
                         'sources': [{'name': 'source.txt', 'url': 'https://example.invalid/source.txt',
                                      'verification': 'pinned_sha256', 'sha256': hashlib.sha256(b'source-alpha').hexdigest()}],
                         'validation_checks': ['toy_alignment']}}}
        self.lock_path = locks / 'v1.yaml'; self.lock_path.write_text(json.dumps(self.lock))
        self.m = lp.db.Manager(self.root, lock_dir=locks)
        self.builder = [sys.executable, '-c', BUILDER]

    def build(self):
        self.m.build_component('alpha', self.builder)
        return self.m.finalize()

    def test_missing_and_empty_read_only(self):
        self.assertEqual(lp.reference_plan(self.m)['action'], 'prepare')
        self.assertFalse(self.root.exists())
        self.m.release.mkdir(parents=True)
        self.assertEqual(lp.reference_plan(self.m)['action'], 'prepare')
        self.assertEqual(list(self.m.release.iterdir()), [])
        self.assertFalse(self.m.lockfile.exists())

    def test_interrupted(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.m.build_component('alpha', self.builder + ['interrupt'])
        plan = lp.reference_plan(self.m)
        self.assertEqual(plan['action'], 'resume_preparation')
        self.assertEqual(plan['reference']['components']['alpha'], 'interrupted')

    def test_ready_read_only(self):
        expected = self.build()
        before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.root.rglob('*')}
        self.assertEqual(lp.reference_plan(self.m), {'action': 'reuse', 'reference': expected})
        self.assertEqual(before, {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.root.rglob('*')})

    def test_finalization_pending(self):
        self.build(); self.m.ready.unlink()
        plan = lp.reference_plan(self.m)
        self.assertEqual(plan['action'], 'resume_preparation')
        self.assertEqual(plan['reference']['state'], 'finalization_pending')
        self.assertFalse(self.m.ready.exists())

    def test_corruption(self):
        self.build(); (self.m.target('alpha') / 'data' / 'index.bin').unlink()
        with self.assertRaisesRegex(lp.db.DatabaseError, 'Component alpha'):
            lp.reference_plan(self.m)

    def test_unknown_release(self):
        self.m.release.mkdir(parents=True)
        p = self.m.release / 'keep.txt'; p.write_text('keep')
        with self.assertRaisesRegex(lp.db.DatabaseError, 'Unrecognized nonempty'):
            lp.reference_plan(self.m)
        self.assertEqual(p.read_text(), 'keep')

    def test_lock_mismatch(self):
        self.build(); self.lock['software']['bowtie2'] = '9.9'
        self.lock_path.write_text(json.dumps(self.lock))
        with self.assertRaisesRegex(lp.db.DatabaseError, 'lock mismatch'):
            lp.reference_plan(lp.db.Manager(self.root, lock_dir=self.lock_path.parent))

    def test_busy(self):
        self.m.initialize()
        with self.m.guard(write=True):
            with self.assertRaises(lp.db.BusyError):
                lp.reference_plan(self.m)

    def test_disabled_or_unrecognized_state(self):
        for state, enabled in [('missing', False), ('preparing', False), ('unknown', True)]:
            with self.subTest(state=state):
                m = Mock(); m.status.return_value = {'state': state, 'build_enabled': enabled}
                with self.assertRaises(lp.PreflightError):
                    lp.reference_plan(m)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        temp = safe_temporary_directory(); self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.here = self.base / 'repo' / 'alpine'; (self.here / 'bin').mkdir(parents=True)
        (self.here / 'conf' / 'references').mkdir(parents=True)
        for name in ('database_manager.py', 'check_sheet.py', 'launcher_preflight.py'):
            shutil.copy2(BASE / 'bin' / name, self.here / 'bin' / name)
        shutil.copy2(BASE / 'run.sh', self.here / 'run.sh')
        shutil.copy2(BASE / 'conf/references/v1.yaml', self.here / 'conf/references/v1.yaml')
        self.image = self.base / 'test.sif'; self.image.write_bytes(b'toy-image')
        self.sha = hashlib.sha256(self.image.read_bytes()).hexdigest()
        self.sidecar = Path(str(self.image) + '.sha256'); self.sidecar.write_text(self.sha + '  old-path\n')
        self.sheet = self.base / 'sheet.csv'
        raw = self.base / 'raw'; raw.mkdir()
        read = raw / 'read.fq'; read.write_text('@r\nA\n+\nI\n')
        self.sheet.write_text(f'sample,assay,read_1,read_2\nS,mgx,{read},\n')
        self.root = self.base / 'db'; self.runs = self.base / 'runs'
        self.settings = dict(DB_ROOT=str(self.root), RUN_ROOT=str(self.runs), PROFILE_SIF=str(self.image),
                             DB_VERSION='v1', NEXTFLOW_MODULE='nextflow/25.10.2', NXF_VER='25.10.2',
                             NEXTFLOW_BIN='nextflow', SLURM_ACCOUNT='test', SLURM_PARTITION='acpu',
                             SLURM_QOS='cpu-normal', SLURM_LONG_QOS='cpu-long', QUEUE_SIZE='50',
                             CONTROLLER_CPUS='2', CONTROLLER_MEM='8G', CONTROLLER_TIME='7-00:00:00',
                             BIND_ROOTS=str(self.base), METAPHLAN_DB='/obsolete/ignored')
        self.write_site()
        tools = self.base / 'tools'; tools.mkdir()
        for name, body in {'sbatch': 'touch "$MOCK_SUBMITTED"; exit 99',
                           'apptainer': 'test "$1" = --version && echo apptainer-test',
                           'nextflow': 'test "$1" = -version && test "$NXF_VER" = 25.10.2 && [[ $NXF_HOME != *@* && $NXF_TEMP != *@* && $NXF_WORK != *@* ]] && echo "version ${MOCK_NXF_VERSION:-25.10.2} build 1"'}.items():
            p = tools / name; p.write_text('#!/bin/bash\n' + body + '\n'); p.chmod(0o755)
        self.init = self.base / 'bash-env'; self.init.write_text('module() { export NXF_HOME=/bad@host NXF_TEMP=/bad@host NXF_WORK=/bad@host; }\n')
        self.submitted = self.base / 'submitted'
        self.env = dict(os.environ, BASH_ENV=str(self.init), PATH=str(tools) + ':' + os.environ['PATH'],
                        MOCK_SUBMITTED=str(self.submitted))

    def write_site(self):
        (self.here / 'site.env').write_text(''.join(f'{k}={v}\n' for k, v in self.settings.items()))

    def launch(self, args=None):
        out = subprocess.run(['bash', str(self.here / 'run.sh')] +
                             (args if args is not None else ['--input', str(self.sheet), '--preflight-only']),
                             env=self.env, text=True, capture_output=True)
        self.assertFalse(self.submitted.exists())
        return out

    def test_shell_missing(self):
        out = self.launch(); self.assertEqual(out.returncode, 0, out.stderr)
        plan = json.loads(out.stdout.split('LAUNCHER_PREFLIGHT_PASSED')[0])
        self.assertEqual(plan['action'], 'prepare')
        self.assertEqual(plan['profile_sif_sha256'], self.sha)
        self.assertFalse(self.root.exists())
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_generated_paired_and_single_sheets(self):
        for layout, names in (('paired', ('s_R1.fastq.gz', 's_R2.fastq.gz')),
                              ('single', ('s.fq.gz',))):
            with self.subTest(layout=layout):
                reads = self.base / layout; reads.mkdir()
                for name in names:
                    with gzip.open(reads / name, 'wt') as f:
                        f.write('@r\nAC\n+\nII\n')
                sheet = self.base / (layout + '.csv')
                generated = subprocess.run([sys.executable, str(BASE / 'bin/generate_samplesheet.py'),
                                            '--reads-dir', str(reads), '--read-type', layout,
                                            '--output', str(sheet)], text=True, capture_output=True)
                self.assertEqual(generated.returncode, 0, generated.stderr)
                out = self.launch(['--input', str(sheet), '--preflight-only'])
                self.assertEqual(out.returncode, 0, out.stderr)
                plan = json.loads(out.stdout.split('LAUNCHER_PREFLIGHT_PASSED')[0])
                self.assertEqual(plan['sample_count'], 1)
                self.assertEqual(plan['samplesheet'], str(sheet))
                self.assertEqual(plan['action'], 'prepare')
                self.assertFalse(self.root.exists())
                self.assertEqual(list(self.runs.iterdir()), [])

    def test_shell_queue_reserves_controller_slot(self):
        for value, expected in (('199', 0), ('200', 2), ('1000', 2)):
            with self.subTest(queue_size=value):
                self.settings['QUEUE_SIZE'] = value
                self.write_site()
                out = self.launch()
                self.assertEqual(out.returncode, expected, out.stderr)
                if expected:
                    self.assertIn('QUEUE_SIZE must be <= 199', out.stderr)
                    self.assertNotIn('LAUNCHER_PREFLIGHT_PASSED', out.stdout)

    def test_shell_invalid_reference(self):
        (self.root / 'v1').mkdir(parents=True); (self.root / 'v1' / 'keep').write_text('keep')
        out = self.launch(); self.assertEqual(out.returncode, 2)
        self.assertIn('Unrecognized nonempty', out.stderr)
        self.assertFalse(self.runs.exists())

    def test_shell_invalid_sif(self):
        self.image.write_bytes(b'bad')
        out = self.launch(); self.assertNotEqual(out.returncode, 0)
        self.assertIn('SHA256 mismatch', out.stderr)

    def test_shell_version_mismatch(self):
        self.env['MOCK_NXF_VERSION'] = '25.10.4'
        out = self.launch(); self.assertNotEqual(out.returncode, 0)
        self.assertIn('Unexpected Nextflow version', out.stderr)
        self.assertNotIn('LAUNCHER_PREFLIGHT_PASSED', out.stdout)
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_shell_missing_config(self):
        (self.here / 'site.env').unlink()
        out = self.launch(); self.assertNotEqual(out.returncode, 0)
        self.assertIn('site.env.example', out.stderr)
        self.assertFalse((self.here / 'site.env').exists())

    def test_shell_requires_explicit_mode(self):
        for args in (['--input', str(self.sheet)], [str(self.sheet), '--smoke']):
            out = self.launch(args); self.assertNotEqual(out.returncode, 0)
            self.assertNotIn('LAUNCHER_PREFLIGHT_PASSED', out.stdout)

    def test_unsafe_alias_or_overlap(self):
        for root in (str(self.base / 'user@host'), str(self.runs / 'db')):
            self.settings['DB_ROOT'] = root; self.write_site()
            out = self.launch(); self.assertNotEqual(out.returncode, 0)
            self.assertFalse(self.runs.exists())

    def test_bad_sheet(self):
        self.sheet.write_text('sample,read_1\nS,/missing.fq\n')
        out = self.launch(); self.assertNotEqual(out.returncode, 0)
        self.assertIn('invalid read_1', out.stderr)


if __name__ == '__main__':
    unittest.main()
