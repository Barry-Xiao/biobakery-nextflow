"""Pinned source acquisition and handoff, entirely synthetic (no network)."""
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from fixture_paths import safe_temporary_directory
sys.path.insert(0,str(Path(__file__).absolute().parents[1]/'bin'))
import database_manager as db
import reference_component_builder as b


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        tmp=safe_temporary_directory(); self.addCleanup(tmp.cleanup)
        base=Path(tmp.name); locks=base/'locks'; locks.mkdir()
        self.source={'name':'toy.tar.gz','url':'https://example.invalid/toy','verification':'pinned_sha256','sha256':hashlib.sha256(b'toy').hexdigest()}
        lock={'schema_version':1,'reference_version':'v1','build_enabled':True,'candidate_audit_lock_sha256':'a'*64,'software':{'bowtie2':'2.5.5'},'components':{'uniref90':{'path':'humann/uniref90','version':'toy','required':['index.bin'],'validation_checks':['toy'],'sources':[self.source]}}}
        (locks/'v1.yaml').write_text(json.dumps(lock)); self.m=db.Manager(base/'db',lock_dir=locks)
        self.m.initialize()

    def download(self,dest,name,url,resumable,small=False):
        self.assertTrue(resumable); p=dest/name; p.write_bytes(b'toy'); return p

    def stage(self):
        stage=self.m.stage('uniref90'); stage.mkdir(parents=True); db.atomic_json(stage/'stage.json',self.m.stage_identity('uniref90')); (stage/'sources').mkdir(); (stage/'data').mkdir(); return stage

    def test_acquisition_then_build_no_network(self):
        with patch.object(b,'fetch',side_effect=self.download) as f:
            self.assertEqual(b.production_acquire(self.m,'uniref90')['action'],'acquired'); self.assertEqual(f.call_count,1)
            b.production_acquire(self.m,'uniref90'); self.assertEqual(f.call_count,1)
        stage=self.stage()
        with self.m.guard(write=True),patch.object(b,'fetch',side_effect=AssertionError('network in build')):
            b.adopt_production_sources(self.m,'uniref90',stage)
        p=stage/'sources'/self.source['name']; q=b.cache_base(self.m,'uniref90')/'sources'/self.source['name']
        self.assertEqual(p.read_bytes(),b'toy'); self.assertNotEqual(p.stat().st_ino,q.stat().st_ino)

    def test_corrupt_cache_fails_closed(self):
        with patch.object(b,'fetch',side_effect=self.download): b.production_acquire(self.m,'uniref90')
        p=b.cache_base(self.m,'uniref90')/'sources'/self.source['name']; p.write_bytes(b'bad')
        with patch.object(b,'fetch',side_effect=AssertionError('must not download')),self.assertRaisesRegex(db.DatabaseError,'Pinned SHA256 mismatch'):
            b.production_acquire(self.m,'uniref90')
        self.assertEqual(p.read_bytes(),b'bad')

    def test_reuse_interrupted_stage_sources(self):
        stage=self.stage(); (stage/'sources'/self.source['name']).write_bytes(b'toy')
        with patch.object(b,'fetch',side_effect=AssertionError('must not download')): b.production_acquire(self.m,'uniref90')
        self.assertEqual((b.cache_base(self.m,'uniref90')/'sources'/self.source['name']).read_bytes(),b'toy')

    def test_missing_acquisition_cannot_download_in_build(self):
        stage=self.stage()
        with self.m.guard(write=True),patch.object(b,'fetch',side_effect=AssertionError('network in build')),self.assertRaises((db.DatabaseError,OSError)):
            b.adopt_production_sources(self.m,'uniref90',stage)

    def test_active_writer_blocks_acquisition(self):
        with self.m.guard(write=True),self.assertRaises(db.BusyError): b.production_acquire(self.m,'uniref90')

    def test_unknown_cache_not_overwritten(self):
        base=b.cache_base(self.m,'uniref90'); base.mkdir(parents=True); (base/'keep').write_text('keep')
        with self.assertRaises((db.DatabaseError,OSError)): b.production_acquire(self.m,'uniref90')
        self.assertEqual((base/'keep').read_text(),'keep')

if __name__=='__main__': unittest.main()
