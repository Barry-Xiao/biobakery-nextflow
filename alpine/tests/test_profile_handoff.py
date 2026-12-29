"""008B synthetic tests; no real software, Slurm or Nextflow execution."""
import csv
import gzip
import json
import sys
from pathlib import Path
import unittest
from fixture_paths import safe_temporary_directory
sys.path.insert(0,str(Path(__file__).absolute().parents[1]/'bin'))
import profile_handoff as h
from preprocess_reads import records


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp=safe_temporary_directory(); self.addCleanup(self.tmp.cleanup)
        self.run=Path(self.tmp.name); self.root=self.run/'profiling-inputs'; self.root.mkdir()
        self.qc=self.run/'results/preprocessing'; (self.qc/'summary').mkdir(parents=True)
        self.folder=self.qc/'per_sample'/'s'; (self.folder/'clean').mkdir(parents=True)
        self.streams={'R1':[b'A'*75,b'C'*80],'R2':[b'G'*76,b'T'*81],'orphan1':[b'N'*77],'orphan2':[]}
        self.make_qc()

    def make_qc(self, paired=True):
        if not paired: self.streams={'R1':[b'A'*75]}
        files={k:f'clean/s_{k}.fastq.gz' for k in self.streams}
        for k,seqs in self.streams.items():
            with gzip.open(self.folder/files[k],'wb') as f:
                for i,seq in enumerate(seqs):
                    f.write(b'@same'+str(i).encode()+b' 1:N:0:x\n'+seq+b'\n+\n'+b'I'*len(seq)+b'\n')
        n=sum(map(len,self.streams.values())); b=sum(len(x) for seqs in self.streams.values() for x in seqs)
        self.account={'status':'passed','sample':'s','layout':'PE' if paired else 'SE','clean_files':files,
                      'repeat_screen':{'retained':{k:len(v) for k,v in self.streams.items()}},'clean_reads':n,'clean_bases':b,
                      'raw_reads':n+3,'quality_removed':1,'contamination_removed':1,'repeat_removed':1}
        self.write_account()
        (self.run/'samplesheet.csv').write_text('sample,assay,read_1,read_2\ns,mgx,/raw/a.fq,'+('/raw/b.fq' if paired else '')+'\n')
        (self.qc/'summary/validation.json').write_text(json.dumps({'status':'passed','samples':['s']}))

    def write_account(self):
        (self.folder/'read_accounting.json').write_text(json.dumps(self.account))

    def stage(self,paired=True):
        h.stage(self.folder,self.root,'s',paired)
        return self.root/'s/s.profiling.fastq.gz'

    def test_pe_all_streams_unique_names_preserved_sequences(self):
        before={p:h.sha(p) for p in (self.folder/'clean').iterdir()}
        inp=self.stage(); actual=list(records(inp))
        expected=[(f'@bb_{k}_{i}'.encode(),seq,b'+',b'I'*len(seq)) for k,seqs in self.streams.items() for i,seq in enumerate(seqs,1)]
        self.assertEqual(actual,expected); self.assertEqual(len({r[0] for r in actual}),5)
        self.assertEqual(before,{p:h.sha(p) for p in before})
        h.sheet(self.run)
        with (self.run/'profiling-samplesheet.csv').open() as f: self.assertEqual(list(csv.DictReader(f)),[{'sample':'s','assay':'mgx','read_1':str(inp),'read_2':''}])
        self.assertIn('/raw/b.fq',(self.run/'samplesheet.csv').read_text())
        with self.assertRaisesRegex(ValueError,'already exists'): self.stage()

    def test_se(self):
        self.make_qc(False); inp=self.stage(False); h.sheet(self.run)
        self.assertEqual(len(list(records(inp))),1)

    def test_missing_stream_and_zero_clean_rejected(self):
        (self.folder/'clean/s_orphan2.fastq.gz').unlink()
        with self.assertRaisesRegex(ValueError,'Missing or linked'): self.stage()
        self.make_qc(); self.account['repeat_screen']['retained']={k:0 for k in self.streams}; self.account['clean_reads']=0; self.write_account()
        with self.assertRaisesRegex(ValueError,'No clean reads'): self.stage()
        self.assertFalse((self.root/'s').exists())

    def test_stream_count_mismatch(self):
        self.account['repeat_screen']['retained']['orphan1']=2; self.account['clean_reads']+=1; self.account['raw_reads']+=1; self.write_account()
        with self.assertRaisesRegex(ValueError,'orphan1 count mismatch'): self.stage()
        self.assertFalse((self.root/'s').exists())

    def mock_profile_tasks(self,inp):
        analysis=self.run/'analysis'; (analysis/'reports').mkdir(parents=True)
        with (analysis/'reports/trace.tsv').open('w') as f:
            f.write('hash\tname\tstatus\texit\n')
            for hh,tool,name in [('aa/111','metaphlan','MGX:TAXONOMIC_PROFILING:metaphlan (s:index)'),('bb/222','humann','MGX:FUNCTIONAL_PROFILING:humann (s)')]:
                f.write(f'{hh}\t{name}\tCOMPLETED\t0\n'); d=analysis/'work'/(hh+'abcd'); d.mkdir(parents=True)
                (d/inp.name).symlink_to(inp)
                cmd=f'metaphlan {inp.name} \\\n  --input_type fastq\nmetaphlan map.tsv \\\n  --input_type bowtie2out\n' if tool=='metaphlan' else f'humann \\\n  --input {inp.name} \\\n  --output .\n'
                (d/'.command.sh').write_text(cmd)
        tax=self.run/'results/taxonomy_metaphlan_4.1.1'; tax.mkdir()
        (tax/'validation.json').write_text(json.dumps({'status':'passed','sample_order':['s'],'samples':{'s':{'reads_processed':5}}}))
        return analysis/'work/bb/222abcd'/inp.name

    def test_verify_actual_task_inputs_and_detect_wrong_file(self):
        inp=self.stage(); h.sheet(self.run); task=self.mock_profile_tasks(inp)
        r=h.verify(self.run); self.assertTrue(r['samples']['s']['humann_input_identity_verified']); self.assertEqual(r['samples']['s']['metaphlan_reads_processed'],5)
        task.unlink(); task.write_bytes(inp.read_bytes())
        with self.assertRaisesRegex(ValueError,'same verified input'): h.verify(self.run)

    def test_verify_tampered_published_file(self):
        inp=self.stage(); h.sheet(self.run); self.mock_profile_tasks(inp)
        with (self.folder/'clean/s_R1.fastq.gz').open('ab') as f: f.write(b'x')
        with self.assertRaisesRegex(ValueError,'published clean FASTQ changed'): h.verify(self.run)

    def test_verify_mismatched_metaphlan_count(self):
        inp=self.stage(); h.sheet(self.run); self.mock_profile_tasks(inp)
        p=self.run/'results/taxonomy_metaphlan_4.1.1/validation.json'; v=json.loads(p.read_text()); v['samples']['s']['reads_processed']=4; p.write_text(json.dumps(v))
        with self.assertRaisesRegex(ValueError,'MetaPhlAn input read count mismatch'): h.verify(self.run)
