"""Synthetic PE/SE completion contract, no real scientific tools or jobs."""
import copy
import csv
import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixture_paths import safe_temporary_directory
sys.path.insert(0,str(Path(__file__).absolute().parents[1]/'bin'))
import analysis_run as ar
import database_manager as db
import functional_tables as ft
import preprocess_reads as qc
import profile_handoff as handoff
import sample_completion as sc
import sample_identity as si
import taxonomy_replay as tax


class CompletionTests(unittest.TestCase):
    def setUp(self):
        tmp=safe_temporary_directory(); self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name); self.run=self.base/'run'; self.run.mkdir()
        self.raw=self.base/'raw'; self.raw.mkdir()
        self.here=self.base/'repo/alpine'; conf=self.here/'conf'; (conf/'references').mkdir(parents=True)
        (conf/si.VERSION_FILE).write_text('1\n'); (conf/'references/v1.yaml').write_text('synthetic lock')
        subprocess.run(['git','init','-q',str(self.here.parent)],check=True)
        subprocess.run(['git','-C',str(self.here.parent),'add','.'],check=True)
        subprocess.run(['git','-C',str(self.here.parent),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','fixture'],check=True)
        (self.run/'provenance').mkdir(); (self.run/'profiling-inputs').mkdir()
        for f in ar.snapshot_files('integrated_pilot'):
            (self.run/f).write_text(f)
        db.atomic_json(self.run/'preprocessing-pilot.json',qc.PILOT_PROFILE)
        shutil.copyfile(conf/'references/v1.yaml',self.run/'reference-lock.yaml')
        lock=db.hash_file(self.run/'reference-lock.yaml')
        manifest={'phase':'sealed','reference_version':'v1','lock_sha256':lock}
        db.atomic_json(self.run/'provenance/database-manifest.json',manifest)
        status={'state':'ready','reference_version':'v1','lock_sha256':lock,'manifest_sha256':db.hash_file(self.run/'provenance/database-manifest.json')}
        images={'profile_sif_sha256':'a'*64,'preprocess_sif_sha256':'b'*64}
        db.atomic_json(self.run/'provenance/reference-status.json',status)
        db.atomic_json(self.run/'initial-status.json',{'reference':status,**images})
        db.atomic_json(self.run/'ready-status.json',{'action':'reuse','reference':status,**images})
        self.rows=[]; self.records={}; self.dirs={}; self.traces={'preprocessing':[],'analysis':[]}
        self.add_sample('pe',True); self.add_sample('se',False)
        # A third sample is intentionally not processed: completion is not
        # contingent on cohort success, reports or derived tables.
        p=self.raw/'pending.fq.gz'; self.fastq(p,1)
        self.rows.append({'sample':'pending','assay':'mgx','read_1':str(p),'read_2':''})
        with (self.run/'samplesheet.csv').open('w',newline='') as f:
            w=csv.DictWriter(f,fieldnames=si.FIELDS); w.writeheader(); w.writerows(self.rows)
        db.atomic_json(self.run/'run-identity.json',{'mode':'integrated_pilot','repo':str(self.here.parent),
            'commit':ar.git_commit(self.here.parent),'files':{name:db.hash_file(self.run/name) for name in ar.snapshot_files('integrated_pilot')}})
        self.records=si.collect_inputs(self.run/'samplesheet.csv',self.raw)
        self.snapshot=si.processing_from_snapshot(self.run,self.here)

    def fastq(self,p,n):
        p.parent.mkdir(parents=True,exist_ok=True)
        with gzip.open(p,'wb') as f:
            for i in range(n): f.write(f'@r{i}\n'.encode()+b'A'*100+b'\n+\n'+b'I'*100+b'\n')

    def write(self,p,text):
        p.parent.mkdir(parents=True,exist_ok=True); p.write_text(text)

    def make_task(self,phase,name,command):
        h=f'{len(self.traces[phase]):02x}/123456'; d=self.run/phase/'work'/(h+'abc'); d.mkdir(parents=True)
        self.traces[phase].append(f'{h}\t{name}\tCOMPLETED\t0')
        self.write(self.run/phase/'reports/trace.tsv','hash\tname\tstatus\texit\n'+'\n'.join(self.traces[phase])+'\n')
        self.write(d/'.command.sh',command)
        return d

    def add_sample(self,s,paired):
        r1=self.raw/f'{s}_R1.fq.gz'; self.fastq(r1,3)
        r2=self.raw/f'{s}_R2.fq.gz' if paired else None
        if r2: self.fastq(r2,3)
        self.rows.append({'sample':s,'assay':'mgx','read_1':str(r1),'read_2':str(r2) if r2 else ''})
        layout='PE' if paired else 'SE'; counts={'R1':2,'R2':2,'orphan1':1,'orphan2':0} if paired else {'R1':2}
        n=sum(counts.values()); folder=self.run/sc.qc_path(s)
        clean={r:f'clean/{s}_{r}.fastq.gz' for r in counts}
        for r,p in clean.items(): self.fastq(folder/p,counts[r])
        account={'status':'passed','sample':s,'layout':layout,'clean_files':clean,'repeat_screen':{'retained':counts},
                 'clean_reads':n,'clean_bases':n*100,'raw_reads':6 if paired else 3,'quality_removed':1,
                 'contamination_removed':0,'repeat_removed':0,'profile':qc.PILOT_PROFILE,'warnings':['low_clean_reads']}
        db.atomic_json(folder/'read_accounting.json',account)
        for p in sc.expected_paths(s,layout,counts):
            if p.startswith(str(sc.qc_path(s))+'/reports/'): self.write(self.run/p,'synthetic QC report\n')
        qd=self.make_task('preprocessing',f'PREPROCESS_SAMPLE ({s})',f"/opt/qc/bin/python -s /code/preprocess_reads.py --sample '{s}' --read1 '{r1}' "+(f"--read2 '{r2}' " if paired else '')+f"--profile '{self.run}/preprocessing-pilot.json' --threads 8\n")
        shutil.copytree(folder,qd/s)
        handoff.stage(folder,self.run/'profiling-inputs',s,paired)
        inp=self.run/'profiling-inputs'/s/f'{s}.profiling.fastq.gz'
        tp={k:self.run/p for k,p in sc.tax_paths(s).items()}; mapping=tp['mapping']
        self.write(mapping,f'r1\tmarker\n#nreads\t{n}\n#avg_read_length\t100.0\n')
        base='#'+tax.INDEX+'\n'
        self.write(tp['humann'],base+f'#metaphlan {inp.name} --input_type fastq -t rel_ab --index {tax.INDEX} --bowtie2out {mapping.name}\n#{n} reads processed\n'+'#'+'\t'.join(tax.HUMANN)+'\nUNCLASSIFIED\t-1\t100.0\t\n')
        self.write(tp['research'],base+f'#metaphlan {mapping.name} --input_type bowtie2out -t rel_ab_w_read_stats --index {tax.INDEX} --unclassified_estimation\n#{n} reads processed\n#Average read length 100.0\n'+'#'+'\t'.join(tax.RESEARCH)+'\nunclassified\t-1\t100.0\t0\t0\n')
        tax.verify(SimpleNamespace(sample=s,index=tax.INDEX,primary_seconds=1,replay_seconds=1,**tp))
        sam=self.run/'results/metaphlan/bzip'/f'{s}_{tax.INDEX}.sam.bz2'; self.write(sam,'synthetic SAM bytes')
        md=self.make_task('analysis',f'MGX:TAXONOMIC_PROFILING:metaphlan ({s}:{tax.INDEX})',f'metaphlan {inp.name} --input_type fastq\nmetaphlan {mapping.name} --input_type bowtie2out\n')
        (md/inp.name).symlink_to(inp)
        for p in [*tp.values(),sam]: shutil.copyfile(p,md/p.name)
        ud=self.make_task('analysis',f'MGX:FUNCTIONAL_PROFILING:humann ({s})',f'humann --input {inp.name} --taxonomic-profile {tp["humann"].name} --output-basename {s}\n')
        (ud/inp.name).symlink_to(inp); (ud/tp['humann'].name).symlink_to(md/tp['humann'].name)
        for feature,p in sc.native_paths(s).items():
            header={'genefamilies':f'# Gene Family\t{s}_Abundance-RPKs','pathabundance':f'# Pathway\t{s}_Abundance','pathcoverage':f'# Pathway\t{s}_Coverage'}[feature]
            self.write(self.run/p,header+'\nUNMAPPED\t0.5\n'); shutil.copyfile(self.run/p,ud/p.name)
        self.write(ud/sc.LOG,'\n'.join(f'{k} = {v}' for k,v in {**ft.NUMERIC_SETTINGS,**ft.TEXT_SETTINGS}.items())+'\n')
        self.dirs[s]=(qd,md,ud)

    def publish(self,s='pe'):
        return sc.publish(self.run,self.records[s],self.snapshot,self.here)

    def certificate(self,s='pe'):
        return self.run/sc.ROOT/s

    def test_pe_se_mixed_independent_and_cache_free(self):
        self.publish('pe'); self.publish('se')
        for d in ('analysis','preprocessing','profiling-inputs'): shutil.rmtree(self.run/d)
        # Temporarily hide only synthetic fixture inputs; never require raw
        # deletion to demonstrate cache-independent verification.
        self.raw.rename(self.base/'hidden_fixture_inputs'); shutil.rmtree(self.here.parent)
        for s in ('pe','se'):
            m=sc.verify(self.run,s); self.assertEqual(m['input']['layout'],s.upper())
            self.assertIn('order-dependent',m['evidence']['limitation'])
            self.assertEqual(set(m['evidence']['clean_counts']),set(handoff.STREAMS if s=='pe' else ('R1',)))
            self.assertFalse(any('orphan2_fastqc' in p for p in m['files']))
        self.assertFalse(self.certificate('pending').exists())
        moved=self.base/'moved'; self.run.rename(moved)
        self.assertEqual(sc.verify(moved,'pe')['sample'],'pe')

    def test_no_overwrite(self):
        self.publish(); before=(self.certificate()/sc.READY).read_bytes()
        with self.assertRaisesRegex(ValueError,'already exists'): self.publish()
        self.assertEqual((self.certificate()/sc.READY).read_bytes(),before)

    def test_missing_output_and_zero_orphan_file_required(self):
        p=self.run/sc.qc_path('pe')/'clean/pe_orphan2.fastq.gz'; p.unlink()
        with self.assertRaises((ValueError,OSError)): self.publish()
        self.assertFalse(self.certificate().exists())

    def test_clean_corruption_before_completion(self):
        p=self.run/sc.qc_path('pe')/'clean/pe_R1.fastq.gz'; p.write_bytes(p.read_bytes()+b'x')
        with self.assertRaisesRegex(ValueError,'published clean FASTQ changed|Published clean FASTQ changed'): self.publish()
        self.assertFalse(self.certificate().exists())

    def test_native_mismatch_before_completion(self):
        p=self.run/sc.native_paths('pe')['genefamilies']; p.write_text(p.read_text()+'extra\t1\n')
        with self.assertRaisesRegex(ValueError,'published output differs'): self.publish()

    def test_same_size_output_corruption_after_completion(self):
        self.publish(); p=self.run/sc.native_paths('pe')['genefamilies']; p.write_text(p.read_text().replace('0.5','0.6'))
        with self.assertRaisesRegex(ValueError,'Output integrity mismatch'): sc.verify(self.run,'pe')

    def test_symlink_output_and_linked_ancestor_rejected(self):
        self.publish(); p=self.run/sc.native_paths('pe')['genefamilies']; dest=self.base/'elsewhere'; p.rename(dest); p.symlink_to(dest)
        with self.assertRaises(db.DatabaseError): sc.verify(self.run,'pe')
        p.unlink(); dest.rename(p)
        folder=p.parent; dest=self.base/'elsewhere_dir'; folder.rename(dest); folder.symlink_to(dest,target_is_directory=True)
        with self.assertRaises(db.DatabaseError): sc.verify(self.run,'pe')

    def test_raw_drift_before_completion(self):
        p=Path(self.records['se']['files']['R1']['path']); p.write_bytes(p.read_bytes()+b'x')
        with self.assertRaisesRegex(ValueError,'Input metadata changed'): self.publish('se')
        self.assertFalse(self.certificate('se').exists())

    def test_wrong_humann_prescreen(self):
        _,_,ud=self.dirs['pe']; p=ud/sc.tax_paths('pe')['humann'].name; p.unlink(); p.write_text('wrong profile')
        with self.assertRaisesRegex(ValueError,'prescreen profile mismatch'): self.publish()

    def test_wrong_profile_input(self):
        _,_,ud=self.dirs['pe']; p=ud/'pe.profiling.fastq.gz'; inp=p.read_bytes(); p.unlink(); p.write_bytes(inp)
        with self.assertRaisesRegex(ValueError,'same verified input'): self.publish()

    def test_failed_trace_and_log_settings(self):
        p=self.run/'analysis/reports/trace.tsv'; original=p.read_text(); p.write_text(original.replace('COMPLETED\t0','FAILED\t1',1))
        with self.assertRaisesRegex(ValueError,'completed task'): self.publish()
        p.write_text(original); log=self.dirs['pe'][2]/sc.LOG; log.write_text(log.read_text().replace('nucleotide subject coverage threshold = 50','nucleotide subject coverage threshold = 0'))
        with self.assertRaisesRegex(ValueError,'subject coverage'): self.publish()

    def test_marker_failure_leaves_incomplete_and_no_overwrite(self):
        original=db.atomic_json
        def fail(path,obj):
            if path.name==sc.READY: raise OSError('simulated interrupted publication')
            return original(path,obj)
        with patch.object(db,'atomic_json',side_effect=fail):
            with self.assertRaisesRegex(OSError,'interrupted'): self.publish()
        self.assertTrue((self.certificate()/sc.MANIFEST).exists()); self.assertFalse((self.certificate()/sc.READY).exists())
        with self.assertRaises(OSError): sc.verify(self.run,'pe')
        with self.assertRaisesRegex(ValueError,'already exists'): self.publish()

    def test_manifest_tampering_and_unknown_schema(self):
        self.publish(); p=self.certificate()/sc.MANIFEST; m=json.loads(p.read_text()); m['schema_version']=sc.SCHEMA+1; db.atomic_json(p,m)
        with self.assertRaisesRegex(ValueError,'checksum mismatch'): sc.verify(self.run,'pe')
        db.atomic_json(self.certificate()/sc.READY,{'schema_version':sc.SCHEMA,'sample':'pe','manifest_sha256':db.hash_file(p)})
        with self.assertRaisesRegex(ValueError,'schema'): sc.verify(self.run,'pe')

    def test_plan_and_snapshot_drift_rejected(self):
        bad=copy.deepcopy(self.snapshot); bad['source_mode']='analysis_plan'
        with self.assertRaisesRegex(ValueError,'integrated pilot'): sc.publish(self.run,self.records['pe'],bad,self.here)
        bad=copy.deepcopy(self.snapshot); bad['code_audit']['git_commit']='0'*40
        with self.assertRaisesRegex(ValueError,'snapshot changed'): sc.publish(self.run,self.records['pe'],bad,self.here)

    def test_single_layout_cohorts(self):
        # Subset selection changes the cohort, never the sample identity.
        for s in ('pe','se'):
            row=next(r for r in self.rows if r['sample']==s)
            with (self.run/'samplesheet.csv').open('w',newline='') as f:
                w=csv.DictWriter(f,fieldnames=si.FIELDS); w.writeheader(); w.writerow(row)
            identity=db.read_json(self.run/'run-identity.json')[0]
            identity['files']['samplesheet.csv']=db.hash_file(self.run/'samplesheet.csv')
            db.atomic_json(self.run/'run-identity.json',identity)
            self.snapshot=si.processing_from_snapshot(self.run,self.here)
            one=si.collect_inputs(self.run/'samplesheet.csv',self.raw)[s]
            self.assertEqual(one['input_identity'],self.records[s]['input_identity'])
            self.publish(s); self.assertEqual(sc.verify(self.run,s)['input']['layout'],s.upper())

    def test_explicit_layout_inventory(self):
        pe=sc.expected_paths('pe','PE',{'R1':2,'R2':2,'orphan1':1,'orphan2':0})
        se=sc.expected_paths('se','SE',{'R1':2})
        prefix='results/preprocessing/per_sample/'
        self.assertIn(prefix+'pe/clean/pe_orphan2.fastq.gz',pe)
        self.assertIn(prefix+'pe/reports/fastqc_clean/pe_clean_orphan1_fastqc.zip',pe)
        self.assertNotIn(prefix+'pe/reports/fastqc_clean/pe_clean_orphan2_fastqc.zip',pe)
        self.assertIn(prefix+'se/clean/se_R1.fastq.gz',se)
        self.assertFalse(any('R2' in p or 'orphan' in p for p in se))
        self.assertFalse(any(p.endswith(('.sam','.sam.bz2')) for p in pe|se))
        self.assertIn('results/humann/humann_v37/main/se_pathcoverage_humann_v37.tsv',se)
        self.assertFalse(any('profiling-inputs' in p or '/merged/' in p for p in pe|se))

    def test_output_drift_before_marker(self):
        original=si.verify_unchanged
        p=self.run/sc.native_paths('pe')['genefamilies']
        def mutate(record):
            result=original(record)
            p.write_text(p.read_text().replace('0.5','0.6'))
            return result
        with patch.object(si,'verify_unchanged',side_effect=mutate):
            with self.assertRaisesRegex(ValueError,'Output changed before completion marker'): self.publish()
        self.assertFalse((self.certificate()/sc.READY).exists())

    def test_qc_report_corruption(self):
        p=self.run/sc.qc_path('pe')/'reports/pe_fastp.html'; p.write_text('changed QC report')
        with self.assertRaisesRegex(ValueError,'Published QC evidence differs'): self.publish()

    def test_missing_output_after_completion(self):
        self.publish(); p=self.run/sc.native_paths('pe')['pathcoverage']; p.unlink()
        with self.assertRaises(OSError): sc.verify(self.run,'pe')

    def test_sam_optional_before_completion(self):
        for sample in ('pe','se'):
            sam = self.run/'results/metaphlan/bzip'/f'{sample}_{tax.INDEX}.sam.bz2'
            # Only synthetic SAM fixtures; neither variant is required.
            sam.unlink()
            (self.dirs[sample][1]/sam.name).unlink()
            self.publish(sample)
            self.assertFalse(any(p.endswith(('.sam','.sam.bz2')) for p in sc.verify(self.run,sample)['files']))

    def test_sam_removal_after_completion(self):
        sample='pe'
        compressed=self.run/'results/metaphlan/bzip'/f'{sample}_{tax.INDEX}.sam.bz2'
        plain=self.run/'results/metaphlan'/tax.INDEX/f'{sample}_{tax.INDEX}.sam'
        self.write(plain,'synthetic uncompressed SAM')
        self.publish(sample)
        # The completion helper itself never deletes either variant.
        self.assertTrue(compressed.exists() and plain.exists())
        compressed.unlink(); plain.unlink()
        self.assertEqual(sc.verify(self.run,sample)['sample'],sample)

    def test_raw_inputs_preserved(self):
        before={p.name:(p.read_bytes(),p.stat().st_ino,p.stat().st_mtime_ns,p.stat().st_ctime_ns,p.stat().st_mode) for p in self.raw.iterdir()}
        self.publish('pe'); self.publish('se')
        sc.verify(self.run,'pe'); sc.verify(self.run,'se')
        after={p.name:(p.read_bytes(),p.stat().st_ino,p.stat().st_mtime_ns,p.stat().st_ctime_ns,p.stat().st_mode) for p in self.raw.iterdir()}
        self.assertEqual(before,after)

    def test_raw_overlap_rejected_before_write(self):
        rawfile=self.run/'synthetic_raw.fq.gz'; self.fastq(rawfile,1)
        record=si.input_record('se','mgx','SE',{'R1':si.fingerprint_file(str(rawfile))})
        before=rawfile.read_bytes()
        with self.assertRaisesRegex(ValueError,'overlaps protected raw read directory'):
            sc.publish(self.run,record,self.snapshot,self.here)
        self.assertFalse((self.run/sc.ROOT).exists())
        self.assertEqual(rawfile.read_bytes(),before)

    def test_raw_overlap_through_alias_rejected(self):
        rawfile=self.run/'synthetic_raw.fq.gz'; self.fastq(rawfile,1)
        alias=self.raw/'raw_alias.fq.gz'; alias.symlink_to(rawfile)
        record=si.input_record('se','mgx','SE',{'R1':si.fingerprint_file(str(alias))})
        with self.assertRaisesRegex(ValueError,'overlaps protected raw read directory'):
            sc.publish(self.run,record,self.snapshot,self.here)
        self.assertFalse((self.run/sc.ROOT).exists())
        self.assertTrue(alias.is_symlink() and rawfile.is_file())
