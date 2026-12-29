#!/usr/bin/env python3
"""Actual-tool synthetic tests; runs inside the candidate QC image."""
from pathlib import Path
import gzip
import random
import subprocess
import tempfile
import os
from preprocess_reads import preprocess, records, name, require


def main():
    r=random.Random(81234)
    def seq(n=150): return ''.join(r.choices('ACGT',k=n))
    with tempfile.TemporaryDirectory(prefix='qc-selftest-') as d:
        root=Path(d); raw=root/'raw'; raw.mkdir(); output=root/'out'; output.mkdir()
        refs={k:seq(1800) for k in ('GRCh38','CHM13v2','PhiX174')}
        fa=root/'ref.fa'; fa.write_text(''.join(f'>{k}|synthetic\n{v}\n' for k,v in refs.items()))
        idx=root/'toy'; subprocess.run(['bowtie2-build','--large-index',str(fa),str(idx)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        h1=refs['GRCh38'][150:300]; h2=refs['CHM13v2'][300:450]; phix=refs['PhiX174'][450:600]; repeat='ACGT'*37+'AC'; low=seq()
        a,b=raw/'test_R1.fastq.gz',raw/'test_R2.fastq.gz'
        rows=[('clean',seq(),seq(),True,True),('host',h1,seq(),True,True),('phix',seq(),phix,True,True),
              ('both_human',h1,h2,True,True),('repeat',repeat,seq(),True,True),('quality_orphan',seq(),low,True,False),
              ('contam_orphan',low,phix,False,True),('mixed',h1,phix,True,True)]
        def write(f,id,s,good): f.write(f'@{id}\n{s}\n+\n'+('I' if good else '!')*len(s)+'\n')
        with gzip.open(a,'wt') as x,gzip.open(b,'wt') as y:
            for key,s,t,g1,g2 in rows: write(x,key+'/1',s,g1); write(y,key+'/2',t,g2)
        before={p:p.read_bytes() for p in (a,b)}
        result=preprocess('testpe',a,b,idx,output/'testpe',2)
        assert result['raw_reads']==16 and result['quality_removed']==2,result
        assert result['host_screen']['removed']=={'human':4,'phix':3,'mixed_human_phix_pair':2},result
        assert result['host_screen']['direct']=={1:3,2:1,3:3},result
        assert result['host_screen']['partner_removed']==2,result
        assert result['repeat_removed']==2 and result['clean_reads']==3,result
        expected={'R1':[b'clean/1'],'R2':[b'clean/2'],'orphan1':[b'quality_orphan/1'],'orphan2':[]}
        for k,v in expected.items(): assert [name(x) for x in records(output/'testpe'/result['clean_files'][k])]==v
        for p,v in before.items(): assert p.read_bytes()==v
        s=raw/'single.fastq.gz'
        with gzip.open(s,'wt') as f:
            for id,seq_,good in [('clean',seq(),True),('host',h1,True),('phix',phix,True),('repeat',repeat,True),('bad',low,False)]: write(f,id,seq_,good)
        result=preprocess('testse',s,None,idx,output/'testse',2)
        assert result['raw_reads']==5 and result['quality_removed']==1 and result['contamination_removed']==2 and result['repeat_removed']==1 and result['clean_reads']==1,result
        # Exercise the actual cohort summary and MultiQC utility, not just versions.
        from preprocessing_report import summarize
        import csv
        sheet=root/'samples.csv'
        with sheet.open('w',newline='') as f:
            w=csv.writer(f); w.writerow(['sample','assay','read_1','read_2']); w.writerow(['testpe','mgx',a,b]); w.writerow(['testse','mgx',s,''])
        summarize(sheet,[output/'testpe',output/'testse'],output/'summary')
        print('PREPROCESSING_IMAGE_SELFTEST_PASSED')

if __name__=='__main__': main()
