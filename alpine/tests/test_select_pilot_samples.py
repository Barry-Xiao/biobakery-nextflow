import csv
import json
import os
from pathlib import Path
import sys
import unittest

from fixture_paths import safe_temporary_directory
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
from select_pilot_samples import main, select


class PilotSelectionTests(unittest.TestCase):
    def setUp(self):
        t = safe_temporary_directory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name)
        self.raw = self.base / 'reads'
        self.raw.mkdir()
        self.sheet = self.base / 'samples.csv'
        self.out = self.base / 'pilot.csv'
        self.rows = []
        for i in reversed(range(1, 87)):
            f = self.raw / f's{i}_R1.fq.gz'
            f.write_bytes(b'x' * i)
            mate = self.raw / f's{i}_R2.fq.gz'
            mate.write_bytes(b'x' * i)
            self.rows.append([f's{i}', 'mgx', str(f), str(mate)])
        self.write_input()

    def write_input(self):
        with self.sheet.open('w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['sample', 'assay', 'read_1', 'read_2'])
            w.writerows(self.rows)

    def run_cli(self, *args, output=None):
        return main(['--input', str(self.sheet), '--output', str(output or self.out),
                     '--reads-root', str(self.raw), *args])

    def test_default(self):
        before = self.sheet.read_bytes()
        self.assertEqual(self.run_cli(), 0)
        report = json.loads(self.out.with_suffix('.selection.json').read_text())
        self.assertEqual(report['selected_sample_order'], ['s86', 's77', 's65', 's43', 's9'])
        self.assertEqual(report['inventory'][-1]['depth'], 172)
        self.assertEqual(self.sheet.read_bytes(), before)
        with self.out.open() as f:
            self.assertEqual([r['sample'] for r in csv.DictReader(f)], report['selected_sample_order'])

    def test_unique_ranks_all_sizes(self):
        for total in range(1, 30):
            values = {str(i): i for i in range(total)}
            for n in range(1, total+1):
                ranked, reasons = select(values, n, 'depth', 42)
                self.assertEqual(len(reasons), n)
                self.assertIn(ranked[-1], reasons)

    def test_strategies(self):
        values = {str(i): i for i in range(10)}
        self.assertEqual(set(select(values, 2, 'largest', 0)[1]), {'8','9'})
        self.assertEqual(set(select(values, 2, 'smallest', 0)[1]), {'0','1'})
        self.assertEqual(select(values, 5, 'random', 7), select(values, 5, 'random', 7))

    def test_actual_depth(self):
        depth = self.base / 'depth.csv'
        depth.write_text('sample,raw_bases\n' + ''.join(f's{i},{100-i}\n' for i in range(1,87)))
        self.assertEqual(self.run_cli('--depth-csv', str(depth), '--metric', 'raw_bases', '--n-samples', '1'), 0)
        r = json.loads(self.out.with_suffix('.selection.json').read_text())
        self.assertEqual(r['selected_sample_order'], ['s1'])

    def test_no_overwrite(self):
        self.out.write_text('keep')
        self.assertEqual(self.run_cli(), 2)
        self.assertEqual(self.out.read_text(), 'keep')
        self.assertFalse(self.out.with_suffix('.selection.json').exists())

    def test_raw_alias_protection(self):
        alias = self.base / 'alias'
        alias.symlink_to(self.raw, target_is_directory=True)
        self.assertEqual(self.run_cli(output=alias / 'pilot.csv'), 2)
        self.assertFalse((self.raw / 'pilot.csv').exists())

    def test_duplicate_inode(self):
        a, b = map(Path, self.rows[0][2:])
        b.unlink(); os.link(a,b)
        self.assertEqual(self.run_cli(), 2)
        self.assertFalse(self.out.exists())

    def test_invalid_n(self):
        self.assertEqual(self.run_cli('--n-samples','87'), 2)
        self.assertFalse(self.out.exists())

    def test_incomplete_depth(self):
        d = self.base / 'depth.csv'; d.write_text('sample,raw_reads\ns1,10\n')
        self.assertEqual(self.run_cli('--depth-csv', str(d)), 2)
        self.assertFalse(self.out.exists())
