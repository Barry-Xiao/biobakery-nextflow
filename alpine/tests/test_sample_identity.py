"""009B-1 synthetic identity tests; no Slurm, SIF, or real FASTQ data."""
import copy
import gzip
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from fixture_paths import safe_temporary_directory
sys.path.insert(0, str(Path(__file__).absolute().parents[1]/'bin'))
import analysis_run as ar
import database_manager as db
import launcher_preflight as lp
import sample_identity as si


class IdentityTests(unittest.TestCase):
    def setUp(self):
        tmp = safe_temporary_directory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.raw = self.base/'reads'; self.raw.mkdir()
        self.r1 = self.raw/'a_R1.fastq.gz'
        self.r2 = self.raw/'a_R2.fastq.gz'
        self.b = self.raw/'b.fastq.gz'
        for p, seq in ((self.r1, b'A'), (self.r2, b'T'), (self.b, b'C')):
            p.write_bytes(gzip.compress(b'@r\n'+seq+b'\n+\nI\n', mtime=0))
        self.sheet = self.base/'sheet.csv'
        self.rows = [f'a,mgx,{self.r1},{self.r2}', f'b,mgx,{self.b},']
        self.write_sheet(self.rows)
        self.science = dict(zip(si.SCIENCE, ('1'*64, '2'*64)))
        self.images = dict(zip(si.IMAGES, ('3'*64, '4'*64)))
        self.reference = {'reference_version':'v1', 'lock_sha256':'5'*64, 'manifest_sha256':'6'*64}

    def write_sheet(self, rows):
        self.sheet.write_text('sample,assay,read_1,read_2\n'+'\n'.join(rows)+'\n')

    def collect(self):
        return si.collect_inputs(self.sheet, self.raw)

    def processing(self, version='1'):
        return si.processing_record(version, self.science, self.images, self.reference)

    def test_subset_order_and_layout(self):
        both = self.collect()
        self.assertEqual(both['a']['layout'], 'PE')
        self.assertEqual(both['b']['layout'], 'SE')
        self.write_sheet(self.rows[::-1]); self.assertEqual(self.collect(), both)
        self.write_sheet(self.rows[:1]); self.assertEqual(self.collect(), {'a':both['a']})

    def test_actual_compressed_byte_hash(self):
        record = self.collect()['a']
        self.assertEqual(record['reads']['R1']['sha256'], hashlib.sha256(self.r1.read_bytes()).hexdigest())
        self.assertEqual(si.verify_unchanged(record), record['input_identity'])
        self.r1.write_bytes(gzip.compress(gzip.decompress(self.r1.read_bytes()), mtime=42))
        self.assertNotEqual(self.collect()['a']['input_identity'], record['input_identity'])
        with self.assertRaises(ValueError): si.verify_unchanged(record)

    def test_same_size_content_change(self):
        old = self.collect()['a']; st = self.r1.stat()
        data = self.r1.read_bytes(); self.r1.write_bytes(data[:-1]+bytes([data[-1]^1]))
        os.utime(self.r1, ns=(st.st_atime_ns,st.st_mtime_ns))
        self.assertNotEqual(self.collect()['a']['input_identity'], old['input_identity'])
        with self.assertRaises(ValueError): si.verify_unchanged(old)

    def test_relocated_copy_is_compatible_but_not_same_run(self):
        old = self.collect()['a']
        dest = self.raw/'moved.fastq.gz'; shutil.copyfile(self.r1,dest); self.r1.unlink()
        self.write_sheet([f'a,mgx,{dest},{self.r2}'])
        new = self.collect()['a']; proc = self.processing()
        self.assertTrue(si.compatible(old,new,proc,proc))
        self.assertNotEqual(old['files'], new['files'])
        with self.assertRaises(OSError): si.verify_unchanged(old)

    def test_access_alias_retained(self):
        physical = self.base/'physical@xsede.org'; physical.mkdir()
        alias = self.base/'alias'; alias.symlink_to(physical, target_is_directory=True)
        read = alias/'read.fq.gz'; shutil.copyfile(self.b,read)
        self.write_sheet([f'b,mgx,{read},'])
        old = si.collect_inputs(self.sheet,alias)['b']
        self.assertEqual(old['files']['R1']['path'],str(read))
        self.assertNotEqual(str(read.resolve()), str(read))
        si.verify_unchanged(old)
        with self.assertRaises(lp.PreflightError): si.fingerprint_file(read.resolve())

    def test_swapped_mates_and_sample_id(self):
        old = self.collect()['a']
        self.write_sheet([f'a,mgx,{self.r2},{self.r1}'])
        self.assertNotEqual(self.collect()['a']['input_identity'],old['input_identity'])
        self.write_sheet([f'other,mgx,{self.r1},{self.r2}'])
        self.assertNotEqual(self.collect()['other']['input_identity'],old['input_identity'])
        self.write_sheet([f'a,mgx,{self.r1},'])
        self.assertNotEqual(self.collect()['a']['input_identity'],old['input_identity'])

    def test_duplicate_inode_rejected(self):
        dup = self.raw/'dup.fq.gz'; os.link(self.r1,dup)
        self.write_sheet(self.rows[:1]+[f'b,mgx,{dup},'])
        with self.assertRaises((lp.PreflightError,ValueError)): self.collect()

    def test_bad_input_rows_and_outside_root(self):
        for rows in ([f'summary,mgx,{self.b},'], [f'b,other,{self.b},'], [f'b,mgx,{self.b}'], [f'b,mgx,{self.b},,extra'], [self.rows[1],self.rows[1]]):
            with self.subTest(rows=rows):
                self.write_sheet(rows)
                with self.assertRaises((lp.PreflightError,ValueError)): self.collect()
        outside = self.base/'outside.fq.gz'; shutil.copyfile(self.b,outside)
        self.write_sheet([f'b,mgx,{outside},'])
        with self.assertRaises(lp.PreflightError): self.collect()

    def test_mutation_during_hashing_detected(self):
        original = si.hashlib.sha256
        class MutatingHash:
            def __init__(self, path): self.h = original(); self.path=path; self.done=False
            def update(self, block):
                self.h.update(block)
                if not self.done:
                    with self.path.open('ab') as f: f.write(b'x')
                    self.done=True
            def hexdigest(self): return self.h.hexdigest()
        with patch.object(si.hashlib,'sha256',side_effect=lambda:MutatingHash(self.r1)):
            with self.assertRaisesRegex(ValueError,'changed during hashing'): si.fingerprint_file(self.r1)

    def test_path_replacement_during_hashing_detected(self):
        original = si.hashlib.sha256
        dest = self.raw/'replacement'; shutil.copyfile(self.r1,dest)
        class ReplacingHash:
            def __init__(self): self.h=original(); self.done=False
            def update(self,block):
                self.h.update(block)
                if not self.done: os.replace(dest,self_path); self.done=True
            def hexdigest(self): return self.h.hexdigest()
        self_path=self.r1
        with patch.object(si.hashlib,'sha256',side_effect=ReplacingHash):
            with self.assertRaisesRegex(ValueError,'changed during hashing|replaced while hashing'): si.fingerprint_file(self.r1)

    def test_empty_and_fifo_rejected(self):
        p=self.raw/'empty'; p.touch()
        with self.assertRaises(ValueError): si.fingerprint_file(p)
        p=self.raw/'fifo'; os.mkfifo(p)
        with self.assertRaises(ValueError): si.fingerprint_file(p)

    def test_identity_tampering_and_unknown_schema(self):
        r=self.collect()['a']; proc=self.processing()
        for field,value in [('schema_version',True),('schema_version',2),('input_identity','0'*64),('reads',{})]:
            bad=copy.deepcopy(r); bad[field]=value
            with self.assertRaises(ValueError): si.compatible(bad,r,proc,proc)
        for field,value in [('schema_version',2),('schema_version',True),('processing_identity','0'*64),('processing_version','2')]:
            bad=copy.deepcopy(proc); bad[field]=value
            with self.assertRaises(ValueError): si.compatible(r,r,bad,proc)

    def test_biological_changes_invalidate(self):
        orig=self.processing(); r=self.collect()['a']
        self.assertFalse(si.compatible(r,r,orig,self.processing('2')))
        for mapping in (self.science,self.images,self.reference):
            for k in mapping:
                with self.subTest(k=k):
                    old=mapping[k]; mapping[k]='v2' if k=='reference_version' else 'a'*64
                    self.assertFalse(si.compatible(r,r,orig,self.processing()))
                    mapping[k]=old

    def test_processing_schema_excludes_resources_and_git(self):
        record=self.processing()
        self.assertEqual(set(record),{'schema_version','processing_version','science','images','reference','processing_identity'})
        for invalid in ('0','01',1,'v1',''):
            with self.assertRaises(ValueError): self.processing(invalid)
        for key in ('cpus','memory','git_commit','queue_size'):
            bad=dict(self.science,**{key:'a'*64})
            with self.assertRaises(ValueError): si.processing_record('1',bad,self.images,self.reference)

    def test_snapshot_audit_and_resource_compatibility(self):
        repo=self.base/'repo'; here=repo/'alpine'; conf=here/'conf'; conf.mkdir(parents=True)
        (conf/si.VERSION_FILE).write_text('1\n'); (conf/'references').mkdir(); (conf/'references/v1.yaml').write_text('lock')
        (repo/'main.nf').write_text('workflow {}\n')
        subprocess.run(['git','init','-q',str(repo)],check=True)
        def commit():
            subprocess.run(['git','-C',str(repo),'add','.'],check=True)
            subprocess.run(['git','-C',str(repo),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','fixture'],check=True)
        commit()
        run=self.base/'run'; run.mkdir(); (run/'provenance').mkdir()
        def snapshot(resources):
            for name in ar.snapshot_files('analysis_plan'):
                (run/name).write_text(resources if name.startswith('resources') else name)
            shutil.copyfile(conf/'references/v1.yaml',run/'reference-lock.yaml')
            lock_hash=db.hash_file(run/'reference-lock.yaml')
            manifest={'phase':'sealed','reference_version':'v1','lock_sha256':lock_hash}
            db.atomic_json(run/'provenance/database-manifest.json',manifest)
            status={'state':'ready','reference_version':'v1','lock_sha256':lock_hash,'manifest_sha256':db.hash_file(run/'provenance/database-manifest.json')}
            db.atomic_json(run/'provenance/reference-status.json',status)
            db.atomic_json(run/'initial-status.json',{'reference':status,**self.images})
            db.atomic_json(run/'ready-status.json',{'action':'reuse','reference':status,**self.images})
            db.atomic_json(run/'run-identity.json',{'mode':'analysis_plan','repo':str(repo),'commit':ar.git_commit(repo),'files':{name:db.hash_file(run/name) for name in ar.snapshot_files('analysis_plan')}})
            return si.processing_from_snapshot(run,here)
        first=snapshot('cpus=8;memory=32;queue=5')
        (repo/'README.md').write_text('documentation only\n'); commit()
        second=snapshot('cpus=16;memory=64;queue=10')
        self.assertEqual(first['processing'],second['processing'])
        self.assertNotEqual(first['code_audit']['git_commit'],second['code_audit']['git_commit'])
        self.assertIn('main.nf',second['code_audit']['tracked_files_sha256'])
        self.assertEqual(second['source_mode'],'analysis_plan')
        (run/'provenance/database-manifest.json').write_text('{}')
        with self.assertRaises((ValueError,KeyError)): si.processing_from_snapshot(run,here)
        (conf/si.VERSION_FILE).write_text('2\n'); commit()
        third=snapshot('cpus=16;memory=64;queue=10')
        self.assertNotEqual(second['processing'],third['processing'])
        (repo/'main.nf').write_text('dirty\n')
        with self.assertRaises(lp.PreflightError): si.processing_from_snapshot(run,here)


if __name__ == '__main__': unittest.main()
