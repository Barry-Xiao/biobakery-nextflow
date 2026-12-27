import csv, gzip, importlib.util, unittest
from fixture_paths import safe_temporary_directory
from pathlib import Path
BASE=Path(__file__).resolve().parents[1]/'bin'
def load(name):
    spec=importlib.util.spec_from_file_location(name,BASE/(name+'.py')); mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); return mod
sheet=load('check_sheet'); tax=load('merge_taxonomy'); subset=load('subset_fastq')
class Tests(unittest.TestCase):
    def test_sheet(self):
        with safe_temporary_directory() as t:
            d=Path(t); r=d/'r.fq'; r.write_text('@r\nAC\n+\nII\n'); s=d/'s.csv'; s.write_text(f'sample,assay,read_1,read_2\nS,mgx,{r},\n'); self.assertEqual(sheet.validate(s),1); s.write_text(s.read_text()+f'X,mgx,{r},\n'); self.assertRaises(ValueError,sheet.validate,s)
    def test_taxonomy(self):
        with safe_temporary_directory() as t:
            d=Path(t); p=d/'p.tsv'; p.write_text('#mpa_vJun23_CHOCOPhlAnSGB_202403\n#clade_name\tclade_taxid\trelative_abundance\tcoverage\testimated_number_of_reads_from_the_clade\nUNCLASSIFIED\t-1\t20\t0\t200\nk__Bacteria|p__A|s__a\t1\t40\t2\t400\nk__Bacteria|p__B|s__b\t2\t20\t1\t200\nk__Archaea|s__c\t3\t20\t1\t200\n'); m=d/'manifest.tsv'; m.write_text(f'sample\tprofile\nS\t{p}\n'); tax.merge(m,d/'out'); f=d/'out/bacteria_only/species/relative_abundance_renorm.tsv'; rows=list(csv.reader(f.read_text().splitlines(),delimiter='\t')); self.assertAlmostEqual(sum(float(r[1]) for r in rows[1:]),100); self.assertEqual(len(rows),3)
    def test_fastq(self):
        with safe_temporary_directory() as t:
            p=Path(t)/'r.fq.gz'
            with gzip.open(p,'wt') as f: f.write('@a 1:N:0:A\nAC\n+\nII\n')
            self.assertEqual(subset.key(next(subset.reads(p))),'@a')
if __name__=='__main__': unittest.main()
