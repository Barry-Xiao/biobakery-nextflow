"""Local algorithm tests. External-tool integration is tested in the candidate SIF."""
import gzip
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from fixture_paths import safe_temporary_directory
BASE=Path(__file__).absolute().parents[1]
sys.path.insert(0,str(BASE/'bin'))
import preprocess_reads as p
import preprocessing_report as report


class Tests(unittest.TestCase):
    def setUp(self):
        tmp=safe_temporary_directory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)

    def fq(self,key,ids):
        f=self.root/(key+'.fastq.gz')
        with gzip.open(f,'wb') as out:
            for id in ids: p.write_record(out,(b'@'+id,b'ACGTAC',b'+',b'IIIIII'))
        return f

    def test_strict_pairs_and_orphans(self):
        a=['a','b','c','d']; paths={'R1':self.fq('R1',[x.encode()+b'/1' for x in a]),'R2':self.fq('R2',[x.encode()+b'/2' for x in a]),'orphan1':self.fq('o1',[b'e/1',b'f/1']),'orphan2':self.fq('o2',[])}
        flags={'R1':bytearray([0,1,0,1]),'R2':bytearray([0,0,3,3]),'orphan1':bytearray([2,0]),'orphan2':bytearray()}
        dest={k:self.root/(k+'.out.gz') for k in paths}
        v=p.filter_reads(paths,flags,dest,True,p.contaminant)
        self.assertEqual(v,{'direct':{1:2,3:2,2:1},'removed':{'human':3,'phix':2,'mixed_human_phix_pair':2},'partner_removed':2,'retained':{'R1':1,'R2':1,'orphan1':1,'orphan2':0}})
        self.assertEqual([p.name(r) for r in p.records(dest['R1'])],[b'a/1']); self.assertEqual([p.name(r) for r in p.records(dest['R2'])],[b'a/2']); self.assertEqual([p.name(r) for r in p.records(dest['orphan1'])],[b'f/1']); self.assertEqual(p.stats(dest['orphan2']),(0,0))

    def test_repeat_strict_pairs(self):
        paths={'R1':self.fq('R1',[b'a/1',b'b/1']),'R2':self.fq('R2',[b'a/2',b'b/2'])}
        dest={k:self.root/(k+'.out.gz') for k in paths}
        v=p.filter_reads(paths,{'R1':bytearray([1,0]),'R2':bytearray([0,0])},dest,True,lambda x,y:'repeat')
        self.assertEqual(v['removed'],{'repeat':2}); self.assertEqual(v['partner_removed'],1); self.assertEqual(v['retained'],{'R1':1,'R2':1})

    def test_invalid_pair_order_and_lengths(self):
        a=self.fq('a',[b'x/1',b'y/1']); b=self.fq('b',[b'y/2',b'x/2'])
        with self.assertRaisesRegex(ValueError,'read order'): list(p.pairs(a,b))
        c=self.fq('c',[b'x/2'])
        with self.assertRaisesRegex(ValueError,'length'): list(p.pairs(a,c))
        d=self.fq('d',[b'x/1',b'y/1'])
        with self.assertRaisesRegex(ValueError,'Swapped'): list(p.pairs(a,d))

    def test_corrupt_fastq(self):
        a=self.root/'bad.fastq'; a.write_bytes(b'@r\nACGT\n+\nII\n')
        with self.assertRaisesRegex(ValueError,'Invalid four-line'): list(p.records(a))
        b=self.fq('truncated',[b'r']); b.write_bytes(b.read_bytes()[:-4])
        with self.assertRaises((EOFError,OSError)): list(p.records(b))

    def test_sam_class(self):
        r=(b'@a/1 comment',b'ACGTAC',b'+',b'IIIIII')
        def sam(flag,ref=b'*',id=b'a',seq=b'ACGTAC'):
            return b'\t'.join([id,str(flag).encode(),ref,b'1',b'0',b'6M',b'*',b'0',b'0',seq,b'IIIIII'])+b'\n'
        self.assertEqual(p.sam_class(sam(4),r),0)
        for ref,i in [(b'GRCh38|x',1),(b'CHM13v2|x',2),(b'PhiX174|x',3)]: self.assertEqual(p.sam_class(sam(0,ref),r),i)
        self.assertEqual(p.sam_class(sam(16,b'GRCh38|x',seq=b'GTACGT'),r),1)
        for line in (sam(0,b'other|x'),sam(256,b'GRCh38|x'),sam(4,id=b'b'),sam(4,seq=b'AAAACC')):
            with self.assertRaises(ValueError): p.sam_class(line,r)

    def test_trf_output_parser(self):
        records=list(p.records(self.fq('a',[b'x',b'y',b'z'])))
        with patch.object(p.subprocess,'run',return_value=subprocess.CompletedProcess([],0,b'@r1\n1 6 2 3.0 2 100 0 20 25 25 25 25 2.0 AC ACACAC\n',b'')):
            self.assertEqual(p.trf_chunk(records,self.root),bytearray([0,1,0]))
        with patch.object(p.subprocess,'run',return_value=subprocess.CompletedProcess([],0,b'@r9\n',b'')):
            with self.assertRaisesRegex(ValueError,'out of range'): p.trf_chunk(records,self.root)

    def test_profile_matches_executed_options(self):
        self.assertEqual(json.loads((BASE/'conf/preprocessing-pilot.json').read_text()),p.PILOT_PROFILE)
        self.assertIn('--disable_trim_poly_g',p.FASTP); self.assertNotIn('--dedup',p.FASTP)

    def test_whole_sample_accounting_with_mock_tools(self):
        # Run the real orchestration, file accounting and output publication; mock only tools.
        raw=self.root/'raw'; raw.mkdir(); out=self.root/'out'; out.mkdir()
        a=raw/'a.fastq.gz'; b=raw/'b.fastq.gz'
        with gzip.open(a,'wb') as x,gzip.open(b,'wb') as y:
            for id in (b'keep',b'host',b'repeat',b'orphan'):
                for stream,mate in ((x,b'/1'),(y,b'/2')): p.write_record(stream,(b'@'+id+mate,b'ACGT'*25,b'+',b'I'*100))
        original=a.read_bytes(),b.read_bytes()
        def trim(cmd,log,commands):
            commands.append('fake fastp'); paths={k:Path(cmd[cmd.index(flag)+1]) for k,flag in (('R1','--out1'),('R2','--out2'),('o1','--unpaired1'),('o2','--unpaired2'))}
            for k,v in paths.items():
                with gzip.open(v,'wb') as f:
                    for r in (list(p.records(a))[:3] if k=='R1' else list(p.records(b))[:3] if k=='R2' else list(p.records(a))[3:] if k=='o1' else []): p.write_record(f,r)
            Path(cmd[cmd.index('--json')+1]).write_text(json.dumps({'summary':{'before_filtering':{'total_reads':8}}}))
        with patch.object(p,'run_command',side_effect=trim),patch.object(p,'fastqc'),patch.object(p,'host_classes',return_value={'R1':bytearray([0,1,0]),'R2':bytearray([0,0,0]),'orphan1':bytearray([0]),'orphan2':bytearray()}),patch.object(p,'repeat_classes',return_value={'R1':bytearray([0,1]),'R2':bytearray([0,0]),'orphan1':bytearray([0]),'orphan2':bytearray()}):
            v=p.preprocess('s',a,b,self.root/'idx',out/'s',2)
        self.assertEqual([v[k] for k in ('raw_reads','quality_removed','contamination_removed','repeat_removed','clean_reads')],[8,1,2,2,3])
        self.assertEqual((a.read_bytes(),b.read_bytes()),original)
        self.assertEqual(list(out.iterdir()),[out/'s']); self.assertEqual(set(x.name for x in (out/'s').iterdir()),{'reports','clean','read_accounting.json'})
        # Mock MultiQC only and verify actual summary fields.
        sheet=self.root/'sheet.csv'; sheet.write_text('sample,assay,read_1,read_2\ns,mgx,x,y\n')
        def mock_multiqc(cmd,**kwargs):
            dest=Path(cmd[cmd.index('--outdir')+1]); (dest/'multiqc_report.html').write_text('report'); data=dest/'multiqc_data'; data.mkdir()
            for m in ('fastqc','fastp'): (data/f'multiqc_{m}.txt').write_text('test')
        with patch.object(report.subprocess,'run',side_effect=mock_multiqc): report.summarize(sheet,[out/'s'],out/'summary')
        self.assertEqual(json.loads((out/'summary/validation.json').read_text())['status'],'passed')

    def test_bad_flag_length_fails(self):
        paths={'R1':self.fq('a',[b'a'])}; dest={'R1':self.root/'out.gz'}
        with self.assertRaisesRegex(ValueError,'Too few flags'): p.filter_reads(paths,{'R1':bytearray()},dest,False,p.contaminant)


if __name__=='__main__': unittest.main()
