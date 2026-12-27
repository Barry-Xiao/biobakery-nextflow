"""Sample sheet CLI regression tests using synthetic compressed reads only."""
import csv
import gzip
import os
from pathlib import Path
import subprocess
import sys
from fixture_paths import safe_temporary_directory
import unittest

BIN = Path(__file__).resolve().parents[1] / 'bin'
sys.path.insert(0, str(BIN))
import check_sheet


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        temp = safe_temporary_directory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.reads = self.base / 'reads'
        self.reads.mkdir()
        self.sheet = self.base / 'samples.csv'

    def read(self, name):
        path = self.reads / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, 'wt') as f:
            f.write('@read\nAC\n+\nII\n')
        return path

    def run_generator(self, layout, *extra, folder=None):
        return subprocess.run([sys.executable, str(BIN / 'generate_samplesheet.py'),
                               '--reads-dir', str(folder or self.reads), '--read-type', layout,
                               '--output', str(self.sheet), *extra], text=True, capture_output=True)

    def success(self, result, count):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('SAMPLESHEET_GENERATED', result.stdout)
        self.assertEqual(check_sheet.validate(self.sheet), count)
        with self.sheet.open(newline='') as f:
            reader = csv.DictReader(f)
            self.assertEqual(reader.fieldnames, ['sample', 'assay', 'read_1', 'read_2'])
            return list(reader)

    def failure(self, result, message):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertFalse(self.sheet.exists())

    def test_paired_sorted_and_naming(self):
        for name in ('z_R1_001.fastq.gz', 'z_R2_001.fastq.gz', 'a_1.fq.gz', 'a_2.fq.gz',
                     'b_R1.FASTQ.GZ', 'b_R2.FASTQ.GZ'):
            self.read(name)
        rows = self.success(self.run_generator('PE'), 3)
        self.assertEqual([r['sample'] for r in rows], ['a', 'b', 'z'])
        self.assertEqual(rows[0], dict(sample='a', assay='mgx', read_1=str(self.reads / 'a_1.fq.gz'),
                                       read_2=str(self.reads / 'a_2.fq.gz')))
        self.assertTrue(all(r['read_2'] for r in rows))

    def test_single(self):
        for name in ('a.fq.gz', 'b_R1.fastq.gz', 'c.FASTQ.GZ'):
            self.read(name)
        rows = self.success(self.run_generator('single'), 3)
        self.assertEqual([r['sample'] for r in rows], ['a', 'b_R1', 'c'])
        self.assertTrue(all(r['read_2'] == '' for r in rows))

    def test_missing_mate(self):
        self.read('a_R1.fastq.gz')
        self.failure(self.run_generator('paired'), 'missing read_2')

    def test_single_rejects_obvious_pair(self):
        self.read('a_R1.fastq.gz'); self.read('a_R2.fastq.gz')
        self.failure(self.run_generator('single'), 'Both mates found')

    def test_duplicate_sample_mate(self):
        self.read('a_R1.fastq.gz'); self.read('a_1.fq.gz'); self.read('a_R2.fastq.gz')
        self.failure(self.run_generator('paired'), 'Duplicate sample/read_1')

    def test_reused_inode(self):
        first = self.read('a_R1.fastq.gz')
        os.link(first, self.reads / 'a_R2.fastq.gz')
        self.failure(self.run_generator('paired'), 'Same FASTQ found twice')

    def test_multiple_lanes(self):
        for lane in ('L001', 'L002'):
            for mate in ('R1', 'R2'):
                self.read(f'a_{lane}_{mate}_001.fastq.gz')
        self.failure(self.run_generator('paired'), 'Multiple sequencing lanes')

    def test_empty_and_broken(self):
        empty = self.reads / 'empty.fq.gz'; empty.touch()
        self.failure(self.run_generator('single'), 'Empty FASTQ')
        empty.unlink(); empty.symlink_to(self.reads / 'missing')
        self.failure(self.run_generator('single'), 'Missing, unreadable')

    def test_recursive_custom_regex(self):
        self.read('one/x-mate1.fq.gz'); self.read('two/x-mate2.fq.gz')
        rows = self.success(self.run_generator('paired', '--recursive', '--pair-regex',
                            r'(?P<sample>.+)-mate(?P<mate>[12])\.fq\.gz'), 1)
        self.assertEqual(rows[0]['sample'], 'x')
        self.assertEqual(rows[0]['read_2'], str(self.reads / 'two/x-mate2.fq.gz'))

    def test_alias_preserved(self):
        self.read('x.fq.gz')
        target = self.base / 'user@domain'; self.reads.rename(target)
        alias = self.base / 'alias'; alias.symlink_to(target, target_is_directory=True)
        rows = self.success(self.run_generator('SE', folder=alias), 1)
        self.assertEqual(rows[0]['read_1'], str(alias / 'x.fq.gz'))
        self.assertNotIn('@', rows[0]['read_1'])

    def test_no_overwrite(self):
        self.read('a.fq.gz'); self.sheet.write_text('keep me')
        result = self.run_generator('single')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Refusing to overwrite', result.stderr)
        self.assertEqual(self.sheet.read_text(), 'keep me')

    def raw_snapshot(self):
        result = {}
        for path in (self.reads, *sorted(self.reads.rglob('*'))):
            info = path.lstat()
            result[str(path.relative_to(self.reads))] = (
                info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns,
                info.st_ctime_ns, info.st_nlink,
                path.read_bytes() if path.is_file() and not path.is_symlink() else None)
        return result

    def test_success_does_not_modify_raw_tree(self):
        self.read('sub/a.fq.gz')
        before = self.raw_snapshot()
        self.success(self.run_generator('single', '--recursive'), 1)
        self.assertEqual(self.raw_snapshot(), before)

    def test_reject_output_in_raw_tree(self):
        self.read('sub/a.fq.gz')
        before = self.raw_snapshot()
        for output in (self.reads / 'samples.csv', self.reads / 'sub/samples.csv'):
            with self.subTest(output=output):
                self.failure(self.run_generator('single', '--recursive', '--output', str(output)),
                             'outside the raw-data directory tree')
                self.assertFalse(output.exists())
                self.assertEqual(self.raw_snapshot(), before)

    def test_reject_output_via_symlink_alias(self):
        self.read('sub/a.fq.gz')
        alias = self.base / 'output-alias'
        alias.symlink_to(self.reads / 'sub', target_is_directory=True)
        input_alias = self.base / 'input-alias'
        input_alias.symlink_to(self.reads, target_is_directory=True)
        before = self.raw_snapshot()
        for folder, output in ((self.reads, alias / 'samples.csv'),
                               (input_alias, self.reads / 'sub/samples.csv')):
            with self.subTest(folder=folder, output=output):
                self.failure(self.run_generator('single', '--recursive', '--output', str(output), folder=folder),
                             'outside the raw-data directory tree')
                self.assertEqual(self.raw_snapshot(), before)

    def test_reject_default_output_from_raw_directory(self):
        self.read('a.fq.gz')
        before = self.raw_snapshot()
        result = subprocess.run([sys.executable, str(BIN / 'generate_samplesheet.py'),
                                 '--reads-dir', str(self.reads), '--read-type', 'single'],
                                cwd=self.reads, text=True, capture_output=True)
        self.failure(result, 'outside the raw-data directory tree')
        self.assertEqual(self.raw_snapshot(), before)

    def test_legacy_wrapper(self):
        self.read('a_1.fq.gz'); self.read('a_2.fq.gz')
        result = subprocess.run(['bash', str(BIN / 'make_samplesheet.sh'), str(self.reads),
                                 'PE', str(self.sheet)], text=True, capture_output=True)
        rows = self.success(result, 1)
        self.assertEqual(rows[0]['sample'], 'a')

    def test_invalid_id_and_no_reads(self):
        self.failure(self.run_generator('single'), 'No .fastq.gz')
        self.read('bad id.fq.gz')
        self.failure(self.run_generator('single'), 'Invalid sample ID')


if __name__ == '__main__':
    unittest.main()
