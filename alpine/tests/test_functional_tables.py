"""Synthetic 007A checks: no real mappings, Slurm, or scientific tools."""
import csv
import json
import os
from pathlib import Path
import sys
import unittest
from fixture_paths import safe_temporary_directory
sys.path.insert(0,str(Path(__file__).absolute().parents[1]/'bin'))
import functional_tables as ft

class FunctionalTests(unittest.TestCase):
    def setUp(self):
        tmp=safe_temporary_directory(); self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name); self.run=self.base/'run'; self.run.mkdir()
        self.utility=self.base/'utility'; self.utility.mkdir()
        for f in ('map_ko_uniref90.txt.gz','map_level4ec_uniref90.txt.gz'):
            (self.utility/f).write_text('mock')
        self.ids=['z','a']; (self.run/'samplesheet.csv').write_text('sample,assay,read_1,read_2\nz,mgx,/z.fq,\na,mgx,/a.fq,\n')
        self.native=self.run/'results/humann/humann_v37/main'; self.native.mkdir(parents=True)
        versions=self.run/'results/pipeline_info'; versions.mkdir()
        (versions/'software_versions.tsv').write_text('tool\tversion\tsteps\nhumann\t3.9\thumann\nmetaphlan\t4.1.1 (11 Mar 2024)\tmetaphlan\n')
        reports=self.run/'analysis/reports'; reports.mkdir(parents=True)
        trace=['hash\tname\tstatus\texit']
        self.log_paths=[]
        for i,s in enumerate(self.ids):
            work=self.run/f'analysis/work/{i:02x}/123456abcdef'; work.mkdir(parents=True)
            trace.append(f'{i:02x}/123456\tMGX:FUNCTIONAL_PROFILING:humann ({s})\tCOMPLETED\t0')
            log=work/'humann-effective.log'; self.log_paths.append(log)
            log.write_text('\n'.join(f'{k} = {v}' for k,v in {**ft.NUMERIC_SETTINGS,**ft.TEXT_SETTINGS}.items())+'\n')
            (work/'.command.sh').write_text('mock humann')
            (self.native/f'{s}_genefamilies_humann_v37.tsv').write_text(f'# Gene Family\t{s}_Abundance-RPKs\nUNMAPPED\t5\nUniRef90_{s}\t5\nUniRef90_{s}|species\t5\n')
            (self.native/f'{s}_pathabundance_humann_v37.tsv').write_text(f'# Pathway\t{s}_Abundance\nUNMAPPED\t2\nUNINTEGRATED\t3\nP1\t5\nP1|species\t5\n')
            (self.native/f'{s}_pathcoverage_humann_v37.tsv').write_text(f'# Pathway\t{s}_Coverage\nUNMAPPED\t1\nP1\t0.5\n')
        (reports/'trace.tsv').write_text('\n'.join(trace)+'\n')
        cwd=Path.cwd(); os.chdir(self.base); self.addCleanup(os.chdir,cwd)
        self.calls=[]
    def execute(self,args):
        self.calls.append([str(a) for a in args]); src=Path(args[args.index('--input')+1]); out=Path(args[args.index('--output')+1]); lines=src.read_text().splitlines()
        if args[0]=='humann_regroup_table':
            out.write_text('\n'.join(lines).replace('UniRef90_','MOCK_')+'\n')
        else:
            rows=[line.split('\t') for line in lines[1:]]
            denom=sum(float(v) for k,v in rows if '|' not in k)
            out.write_text(lines[0]+'\n'+'\n'.join(f'{k}\t{float(v)/denom*1e6:.6g}' for k,v in rows)+'\n')
    def test_build_and_merge(self):
        before={p:ft.sha(p) for p in self.native.iterdir()}
        out=self.base/'out'; ft.build(self.run,self.utility,out,self.execute)
        report=json.loads((out/'validation.json').read_text()); self.assertEqual(report['sample_order'],self.ids)
        self.assertEqual(len(report['merged_files']),11); self.assertEqual(len(self.calls),16)
        self.assertEqual((out/'merged/genefamilies.native.tsv').read_text().splitlines()[0],'feature\tz\ta')
        self.assertIn('UniRef90_z\t5\t0',(out/'merged/genefamilies.native.tsv').read_text())
        self.assertIn('UNMAPPED\t500000\t500000',(out/'merged/genefamilies.cpm.tsv').read_text())
        self.assertIn('P1\t0.5\t0.5',(out/'merged/pathcoverage.native.tsv').read_text())
        self.assertFalse((out/'per_sample/z/ko.native.tsv').exists())
        self.assertEqual(before,{p:ft.sha(p) for p in self.native.iterdir()})
        self.assertIn('order-dependent',(out/'KNOWN_LIMITATIONS.txt').read_text())
        self.assertIn('--special',self.calls[-1]); self.assertIn('--groups',self.calls[2]); self.assertIn('uniref90_rxn',self.calls[2])
    def test_log_threshold_rejected(self):
        p=self.log_paths[0]; p.write_text(p.read_text().replace('nucleotide subject coverage threshold = 50','nucleotide subject coverage threshold = 0'))
        with self.assertRaisesRegex(ValueError,'subject coverage'): ft.build(self.run,self.utility,self.base/'out',self.execute)
        self.assertFalse((self.base/'out/validation.json').exists())
    def test_cpm_special_and_strata(self):
        raw={'UNMAPPED':'5','x':'5','x|s':'5'}
        self.assertEqual(ft.verify_cpm(raw,{'UNMAPPED':'500000','x':'500000','x|s':'500000'}),10)
        with self.assertRaises(ValueError): ft.verify_cpm(raw,{'UNMAPPED':'0','x':'1000000','x|s':'1000000'})
        with self.assertRaises(ValueError): ft.verify_cpm(raw,{'x':'1000000','x|s':'1000000'})
    def test_wrong_sample_and_duplicate(self):
        p=self.native/'z_genefamilies_humann_v37.tsv'; p.write_text('# Gene Family\ta_Abundance-RPKs\nx\t1\n')
        with self.assertRaisesRegex(ValueError,'header'): ft.table(p,'z','genefamilies')
        p.write_text('# Gene Family\tz_Abundance-RPKs\nx\t1\nx\t2\n')
        with self.assertRaisesRegex(ValueError,'duplicate'): ft.table(p,'z','genefamilies')
    def test_trace_missing(self):
        p=self.run/'analysis/reports/trace.tsv'; p.write_text('\n'.join(p.read_text().splitlines()[:2])+'\n')
        with self.assertRaisesRegex(ValueError,'Missing HUMAnN'): ft.work_paths(self.run,self.ids)
    def test_no_overwrite(self):
        out=self.base/'out'; out.mkdir(); (out/'sentinel').write_text('keep')
        with self.assertRaisesRegex(ValueError,'Output exists'): ft.build(self.run,self.utility,out,self.execute)
        self.assertEqual((out/'sentinel').read_text(),'keep')
