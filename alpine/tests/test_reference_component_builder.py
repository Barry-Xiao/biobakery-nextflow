"""Small fixtures only: never contact reference servers or run a real SIF."""
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
from fixture_paths import safe_temporary_directory
import unittest
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).absolute().parents[1]/'bin'))
import reference_component_builder as b
import database_manager as db


def sha(data): return hashlib.sha256(data).hexdigest()


def tar(path, entries):
    with tarfile.open(path,'w:gz') as tf:
        for name,data in entries:
            m=tarfile.TarInfo(name)
            if data is None:
                m.type=tarfile.SYMTYPE; m.linkname='/etc/passwd'; tf.addfile(m)
            else:
                m.size=len(data); tf.addfile(m,io.BytesIO(data))


class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp=safe_temporary_directory(); self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name); self.locks=self.base/'locks'; self.locks.mkdir()
        self.source={'name':'toy.tar.gz','url':'https://example.invalid/toy','verification':'pinned_sha256','sha256':sha(b'toy'),'md5':hashlib.md5(b'toy').hexdigest()}
        self.spec={'schema_version':1,'reference_version':'v1','build_enabled':True,'candidate_audit_lock_sha256':'a'*64,'software':{'bowtie2':'2.5.5'},'components':{'uniref90':{'path':'humann/uniref90','version':'toy','required':['toy.dmnd'],'validation_checks':['test'],'sources':[self.source]}}}
        self.make_manager()
        self.stage=self.m.stage('uniref90'); self.stage.mkdir(parents=True); (self.stage/'sources').mkdir(); (self.stage/'data').mkdir()

    def make_manager(self):
        (self.locks/'v1.yaml').write_text(json.dumps(self.spec)); self.m=db.Manager(self.base/'db',lock_dir=self.locks)

    def candidate(self):
        cache=self.m.root/'.v1-source-audit'; cache.mkdir(exist_ok=True); (cache/'uniref90.lock').touch()
        base=cache/'uniref90'; (base/'sources').mkdir(parents=True); (base/'sources'/self.source['name']).write_bytes(b'toy')
        (base/'identity.json').write_text(json.dumps({'component':'uniref90','lock_sha256':'a'*64}))
        (base/'audit.json').write_text(json.dumps({'component':'uniref90','mode':'audit','candidate_only':True,'lock_sha256':'a'*64,'sources':[{'name':self.source['name'],'sha256':self.source['sha256']}]}))
        return base

    def test_candidate_reused_no_network_and_independent(self):
        base=self.candidate()
        with patch.object(b,'fetch',side_effect=AssertionError('must not download')):
            b.acquire(self.m,'uniref90',self.stage); b.acquire(self.m,'uniref90',self.stage)
        path=self.stage/'sources'/self.source['name']; self.assertEqual(path.read_bytes(),b'toy')
        self.assertNotEqual(path.stat().st_ino,(base/'sources'/self.source['name']).stat().st_ino)

    def test_candidate_corruption_fails_without_network(self):
        base=self.candidate(); (base/'sources'/self.source['name']).write_bytes(b'bad')
        with patch.object(b,'fetch',side_effect=AssertionError('must not download')),self.assertRaisesRegex(db.DatabaseError,'Pinned SHA256 mismatch'):
            b.acquire(self.m,'uniref90',self.stage)
        self.assertEqual((base/'sources'/self.source['name']).read_bytes(),b'bad')

    def test_audit_mismatch_fails(self):
        base=self.candidate(); (base/'audit.json').write_text('{}')
        with patch.object(b,'fetch',side_effect=AssertionError('must not download')),self.assertRaises((KeyError,db.DatabaseError)):
            b.acquire(self.m,'uniref90',self.stage)

    def test_fresh_pinned_download(self):
        def mock_fetch(dest,name,url,resumable,small=False):
            self.assertTrue(resumable); (dest/name).write_bytes(b'toy'); return dest/name
        with patch.object(b,'fetch',mock_fetch): b.acquire(self.m,'uniref90',self.stage)
        with patch.object(b,'fetch',side_effect=AssertionError('must not download')): b.acquire(self.m,'uniref90',self.stage)

    def test_resume_copy_owned_partial(self):
        self.candidate(); (self.stage/'sources'/(self.source['name']+'.part')).write_bytes(b'partial')
        b.acquire(self.m,'uniref90',self.stage)
        self.assertEqual((self.stage/'sources'/self.source['name']).read_bytes(),b'toy')
        self.assertFalse((self.stage/'sources'/(self.source['name']+'.part')).exists())

    def test_unknown_stage_sources_stop(self):
        (self.stage/'sources'/'unexpected').write_bytes(b'data')
        with self.assertRaisesRegex(db.DatabaseError,'Unrecognized'): b.acquire(self.m,'uniref90',self.stage)

    def test_safe_extract_and_count(self):
        p=self.base/'a.tar.gz'; tar(p,[('dir/foo',b'a'),('bar',b'b')]); out=self.base/'out'; out.mkdir()
        self.assertEqual(b.extract_archive(p,out,2),{'foo':1,'bar':1})
        self.assertEqual((out/'foo').read_bytes(),b'a')

    def test_reject_archive_traversal_links_collision_count(self):
        for i,items in enumerate([[('../escape',b'a')],[('link',None)],[('a/foo',b'a'),('b/foo',b'b')],[('foo',b'a')]]):
            p=self.base/f'a{i}.tar.gz'; tar(p,items); out=self.base/f'out{i}'; out.mkdir()
            with self.assertRaises(db.DatabaseError): b.extract_archive(p,out,2)
        self.assertFalse((self.base/'escape').exists())

    def test_host_fasta_prefix_and_counts(self):
        src=self.stage/'sources'; out=self.stage/'data'; work=self.stage/'build-work'; work.mkdir()
        refs=[('GRCh38','same'),('CHM13v2','same'),('PhiX174','NC_001422.1')]; sources=[]
        for label,token in refs:
            name=label+'.fa'; (src/name).write_text('>'+token+' description\n'+'ACGT'*40+'\n'); sources.append({'name':name,'fasta_expected':{'sequence_count':1,'bases':160}})
        spec={'index':{'reference_order':[x[0] for x in refs],'header_prefixes':[x[0]+'|' for x in refs]},'sources':sources}
        seen,_=b.make_host(src,spec,work,out); self.assertEqual(seen,{x+'|'+y for x,y in refs})
        self.assertEqual((work/'reads.fasta').read_text().count('>'),3)

    def report(self):
        return {'component':'uniref90','lock_sha256':self.m.fingerprint,'container_sha256':'b'*64,'data_sha256':{'toy.dmnd':sha(b'data')}}

    def test_publish_and_recover_after_data_rename(self):
        work=self.stage/'build-work'; (work/'data').mkdir(parents=True); (work/'data/toy.dmnd').write_bytes(b'data')
        r=self.report(); b.publish_data(self.stage,r,'uniref90',self.m.fingerprint,'b'*64)
        self.assertFalse(work.exists()); self.assertEqual((self.stage/'data/toy.dmnd').read_bytes(),b'data')
        # Re-enter after manager interruption before receipt creation.
        b.publish_data(self.stage,r,'uniref90',self.m.fingerprint,'b'*64)

    def test_publish_corruption_stops(self):
        (self.stage/'data/toy.dmnd').write_bytes(b'bad!')
        with self.assertRaisesRegex(db.DatabaseError,'checksum mismatch'):
            b.publish_data(self.stage,self.report(),'uniref90',self.m.fingerprint,'b'*64)
        self.assertEqual((self.stage/'data/toy.dmnd').read_bytes(),b'bad!')

    def test_sidecar_pin(self):
        p=self.base/'toy.md5'; p.write_text(self.source['md5']+'  toy.tar.gz\n')
        s=dict(self.source,checksum_entry='toy.tar.gz',checksum_sha256=sha(p.read_bytes())); b.verify_sidecar(p,s)
        p.write_text('0'*32+'  toy.tar.gz\n')
        with self.assertRaises(db.DatabaseError): b.verify_sidecar(p,s)


if __name__=='__main__': unittest.main()
