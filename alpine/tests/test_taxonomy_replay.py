import csv
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from fixture_paths import safe_temporary_directory

spec = importlib.util.spec_from_file_location('taxonomy_replay', Path(__file__).resolve().parents[1] / 'bin/taxonomy_replay.py')
tax = importlib.util.module_from_spec(spec); spec.loader.exec_module(tax)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = safe_temporary_directory(); self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name)
        self.source = self.run / 'results/metaphlan' / tax.INDEX; self.source.mkdir(parents=True)

    def fixture(self, sample, no_taxa=False):
        stem = self.source / f'{sample}_{tax.INDEX}'
        a = SimpleNamespace(sample=sample, index=tax.INDEX, primary_seconds=160, replay_seconds=32,
            mapping=Path(str(stem) + '_bowtie2.tsv'), humann=Path(str(stem) + '_profile.tsv'),
            research=Path(str(stem) + '_research.tsv'), report=Path(str(stem) + '_research.json'))
        a.mapping.write_text('r1\tmarker\n#nreads\t1000\n#avg_read_length\t100.0')
        base = '#' + tax.INDEX + '\n'
        hcmd = f'#metaphlan reads.fastq --input_type fastq -t rel_ab --index {tax.INDEX} --bowtie2out {a.mapping.name}\n#1000 reads processed\n'
        rcmd = f'#metaphlan {a.mapping.name} --input_type bowtie2out -t rel_ab_w_read_stats --index {tax.INDEX} --unclassified_estimation\n#1000 reads processed\n'
        a.humann.write_text(base + hcmd + '#' + '\t'.join(tax.HUMANN) + '\n' + (
            'UNCLASSIFIED\t-1\t100.0\t\n' if no_taxa else
            'k__Bacteria\t2\t75.0\t\n'
            'k__Bacteria|p__A\t2|1\t75.0\t\n'
            'k__Bacteria|p__A|s__A\t2|1|3\t75.0\talt_species\n'
            'k__Archaea\t2157\t25.0\t\n'))
        a.research.write_text(base + rcmd + '#Average read length 100.0\n#' + '\t'.join(tax.RESEARCH) + '\n' + (
            'unclassified\t-1\t100.0\t0\t0\n' if no_taxa else
            'UNCLASSIFIED\t-1\t20.0\t-\t300\n'
            'k__Bacteria\t2\t60.0\t1.2\t500\n'
            'k__Bacteria|p__A\t2|1\t60.0\t1.2\t500\n'
            'k__Bacteria|p__A|s__A\t2|1|3\t60.0\t1.2\t500\n'
            'k__Archaea\t2157\t20.0\t0.4\t200\n'))
        return a

    def test_native_replay_and_merge(self):
        for a in (self.fixture('z'), self.fixture('a', True)):
            original = a.humann.read_bytes(); tax.verify(a); self.assertEqual(original, a.humann.read_bytes())
        (self.run / 'samplesheet.csv').write_text('sample,assay,read_1,read_2\nz,mgx,x,\na,mgx,y,\n')
        tax.merge(self.run)
        out = self.run / 'results/taxonomy_metaphlan_4.1.1'
        self.assertEqual((out / 'bacteria_only/species/relative_abundance_renorm.tsv').read_text(),
            'clade_name\tz\ta\nk__Bacteria|p__A|s__A\t100.0\tNA\n')
        self.assertIn('UNCLASSIFIED\tNA\t0.0\n', (out / 'all_taxa/coverage.tsv').read_text())
        self.assertEqual(json.loads((out / 'validation.json').read_text())['sample_order'], ['z','a'])

    def test_count_mismatch(self):
        a = self.fixture('x'); a.mapping.write_text(a.mapping.read_text().replace('1000', '2000'))
        with self.assertRaisesRegex(ValueError, 'Processed read counts'): tax.verify(a)

    def test_missing_metadata(self):
        a = self.fixture('x'); a.mapping.write_text('r1\tmarker\n')
        with self.assertRaisesRegex(ValueError, 'missing mapping metadata'): tax.verify(a)

    def test_abundance_mismatch(self):
        a = self.fixture('x'); a.research.write_text(a.research.read_text().replace('60.0', '50.0'))
        with self.assertRaisesRegex(ValueError, 'rescaling mismatch'): tax.verify(a)

    def test_replay_requires_mapping_mode(self):
        a = self.fixture('x'); a.research.write_text(a.research.read_text().replace('--input_type bowtie2out', '--input_type fastq'))
        with self.assertRaisesRegex(ValueError, 'Unexpected native profiling command'): tax.verify(a)

    def test_changed_published_profile(self):
        a = self.fixture('x'); tax.verify(a)
        a.research.write_text(a.research.read_text() + '#modified\n')
        (self.run / 'samplesheet.csv').write_text('sample\nx\n')
        with self.assertRaisesRegex(ValueError, 'profile changed'): tax.merge(self.run)

if __name__ == '__main__': unittest.main()
