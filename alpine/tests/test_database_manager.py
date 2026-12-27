"""Small local reference fixtures only; never download biological data."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from fixture_paths import safe_temporary_directory
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'bin' / 'database_manager.py'
spec = importlib.util.spec_from_file_location('database_manager', SCRIPT)
db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db)

BUILDER = r'''
import hashlib, json, os, pathlib, sys
p = pathlib.Path(os.environ['REFERENCE_STAGE']); n = os.environ['REFERENCE_COMPONENT']
(p/'data'/'index.bin').write_bytes(b'index-'+n.encode())
(p/'sources'/'source.txt').write_bytes(b'source-'+n.encode())
if n == 'beta':
    (p/'sources'/'source.md5').write_text(hashlib.md5(b'source-beta').hexdigest()+'  source.txt\n')
if len(sys.argv) > 1 and sys.argv[1] == 'interrupt':
    sys.exit(7)
checks = {'toy_alignment': not (len(sys.argv) > 1 and sys.argv[1] == 'failcheck')}
(p/'validation.json').write_text(json.dumps({'component':n,'lock_sha256':os.environ['REFERENCE_LOCK_SHA256'],
    'software':{'bowtie2':'2.5.5'}, 'container_sha256':'a'*64, 'checks':checks}))
'''


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = safe_temporary_directory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'db'
        self.locks = self.base / 'locks'
        self.locks.mkdir()
        self.lock = {'schema_version':1, 'reference_version':'v1', 'build_enabled':True,
                     'software':{'bowtie2':'2.5.5'}, 'components':{}}
        for n in ('alpha','beta'):
            source = {'name':'source.txt','url':'https://example.invalid/source.txt',
                      'verification':'pinned_sha256','sha256':hashlib.sha256(('source-'+n).encode()).hexdigest()}
            if n == 'beta':
                source.update(verification='pinned_md5', md5=hashlib.md5(b'source-beta').hexdigest(),
                              checksum_name='source.md5', checksum_entry='source.txt', checksum_url='https://example.invalid/source.md5')
            self.lock['components'][n] = {'path':'references/'+n,'version':'toy-v1','required':['index.bin'],
                                         'sources':[source],'validation_checks':['toy_alignment']}
        self.lock_path = self.locks / 'v1.yaml'
        self.write_lock()
        self.m = db.Manager(self.root, lock_dir=self.locks)
        self.builder = [sys.executable, '-c', BUILDER]

    def write_lock(self):
        self.lock_path.write_text(json.dumps(self.lock, indent=2)+'\n')

    def build(self):
        self.m.build_component('alpha', self.builder)
        self.m.build_component('beta', self.builder)
        return self.m.finalize()

    def assert_error(self, pattern, func, *args, **kwargs):
        with self.assertRaisesRegex(db.DatabaseError, pattern):
            func(*args, **kwargs)

    def test_empty_and_missing_status_never_writes(self):
        self.assertEqual(self.m.status()['state'],'missing')
        self.assertFalse(self.root.exists())
        self.m.release.mkdir(parents=True)
        self.assertEqual(self.m.status()['state'],'missing')
        self.assertEqual(list(self.m.release.iterdir()), [])
        self.assertFalse(self.m.lockfile.exists())

    def test_first_build_and_repeat_no_builder(self):
        self.assertEqual(self.m.initialize()['state'],'preparing')
        first = self.build()
        self.assertEqual(first['state'],'ready')
        fail = [sys.executable,'-c','raise Exception("must not run")']
        self.assertEqual(self.m.build_component('alpha', fail), first)
        self.assertEqual(self.m.initialize(), first)
        self.assertEqual(self.m.finalize(), first)
        self.assertEqual(self.m.status(full=True), first)

    def test_independent_of_cache_and_relocated(self):
        first = self.build()
        cache = self.base/'nextflow-work'; cache.mkdir(); shutil.rmtree(cache)
        dest = self.base/'new-root'; dest.mkdir()
        shutil.copytree(self.m.release,dest/'v1')
        m2 = db.Manager(dest,lock_dir=self.locks)
        self.assertEqual(m2.status()['manifest_sha256'],first['manifest_sha256'])
        self.assertEqual(m2.status(full=True)['state'],'ready')
        self.assertFalse(m2.lockfile.exists())

    def test_read_only_status_no_writes(self):
        self.build()
        before = {str(p):p.stat().st_mtime_ns for p in self.root.rglob('*')}
        with patch.object(db, 'atomic_json', side_effect=AssertionError('write')), patch.object(Path,'mkdir',side_effect=AssertionError('mkdir')):
            self.assertEqual(self.m.status()['state'],'ready')
            self.assertEqual(self.m.status(full=True)['state'],'ready')
        self.assertEqual(before,{str(p):p.stat().st_mtime_ns for p in self.root.rglob('*')})

    def test_lock_change(self):
        self.build(); self.lock['software']['bowtie2']='9.9'; self.write_lock()
        m2=db.Manager(self.root, lock_dir=self.locks)
        self.assert_error('lock mismatch',m2.status)

    def test_unsupported_unsafe(self):
        self.assert_error('Unsupported',db.Manager,self.root,'v2',self.locks)
        self.assert_error('Invalid DB_VERSION',db.Manager,self.root,'../v1',self.locks)
        self.assert_error('@-free',db.Manager,self.base/'foo@bar','v1',self.locks)
        self.assert_error('absolute',db.Manager,'relative','v1',self.locks)
        self.assert_error('absolute',db.Manager,'/tmp/../root','v1',self.locks)

    def test_safe_alias_not_canonicalized(self):
        actual=self.base/'user@domain'; actual.mkdir()
        alias=self.base/'safe'; alias.symlink_to(actual,target_is_directory=True)
        m=db.Manager(alias,lock_dir=self.locks); m.initialize()
        self.assertEqual(m.root,alias)
        self.assertTrue((actual/'v1'/db.MANIFEST).is_file())

    def test_missing_previously_published_file_stops(self):
        self.build(); (self.m.target('alpha')/'data'/'index.bin').unlink()
        self.assert_error('Component alpha',self.m.status)
        self.assert_error('Component alpha',self.m.build_component,'alpha',self.builder)

    def test_missing_bundle_with_removed_marker_still_stops(self):
        self.build(); self.m.ready.unlink(); shutil.rmtree(self.m.target('alpha'))
        self.assert_error('Previously published bundle missing',self.m.status)
        self.assert_error('Previously published bundle missing',self.m.initialize)

    def test_same_size_same_timestamp_corruption_full(self):
        self.build(); p=self.m.target('alpha')/'data'/'index.bin'; s=p.stat()
        p.write_bytes(b'X'*s.st_size); os.utime(p,ns=(s.st_atime_ns,s.st_mtime_ns))
        self.assertEqual(self.m.status()['state'],'ready')
        self.assert_error('SHA256 mismatch',self.m.status,True)

    def test_size_and_timestamp_checks(self):
        self.build(); p=self.m.target('alpha')/'data'/'index.bin'; s=p.stat()
        os.utime(p,ns=(s.st_atime_ns,s.st_mtime_ns+2_000_000_000))
        self.assert_error('Modification time changed',self.m.status)
        self.assertEqual(self.m.status(full=True)['state'],'ready')
        p.write_bytes(b'longer than old data file')
        self.assert_error('size/record mismatch',self.m.status)

    def test_unknown_release_and_extra_file(self):
        self.m.release.mkdir(parents=True); p=self.m.release/'personal.txt'; p.write_text('preserve')
        self.assert_error('Unrecognized nonempty',self.m.initialize); self.assertEqual(p.read_text(),'preserve')
        p.unlink(); self.build(); p.write_text('preserve')
        self.assert_error('Unknown file',self.m.status); self.assertEqual(p.read_text(),'preserve')

    def test_unexpected_extra_data_file(self):
        self.build(); (self.m.target('alpha')/'data'/'extra.bin').write_bytes(b'1')
        self.assert_error('inventory changed',self.m.status)

    def test_symlink_or_hardlink_rejected(self):
        self.build(); p=self.m.target('alpha')/'data'/'index.bin'; outside=self.base/'outside'; outside.write_bytes(p.read_bytes())
        p.unlink(); p.symlink_to(outside)
        self.assert_error('links are prohibited',self.m.status)
        p.unlink(); os.link(outside,p)
        self.assert_error('links are prohibited',self.m.status)

    def test_interrupted_build_resumes(self):
        with self.assertRaises(subprocess.CalledProcessError): self.m.build_component('alpha',self.builder+['interrupt'])
        self.assertEqual(self.m.status()['components']['alpha'],'interrupted')
        self.assertFalse(self.m.target('alpha').exists())
        self.m.build_component('alpha',self.builder)
        self.assertEqual(self.m.status()['components']['alpha'],'valid')

    def test_unrecognized_stage_stops(self):
        self.m.initialize(); stage=self.m.stage('alpha'); stage.mkdir(parents=True)
        with self.assertRaises((db.DatabaseError,OSError)): self.m.status()
        self.assertTrue(stage.exists())

    def test_stage_link_stops_before_builder(self):
        with self.assertRaises(subprocess.CalledProcessError): self.m.build_component('alpha',self.builder+['interrupt'])
        p=self.m.stage('alpha')/'data'/'index.bin'; p.unlink(); p.symlink_to(self.base/'not-created')
        self.assert_error('links are prohibited',self.m.build_component,'alpha',self.builder)
        self.assertFalse((self.base/'not-created').exists())

    def test_builder_validation_failure(self):
        self.assert_error('validation missing or failed',self.m.build_component,'alpha',self.builder+['failcheck'])
        self.assertFalse(self.m.target('alpha').exists()); self.assertFalse(self.m.ready.exists())

    def test_source_pin_and_md5_rejected(self):
        self.lock['components']['alpha']['sources'][0]['sha256']='0'*64; self.write_lock()
        m=db.Manager(self.root,lock_dir=self.locks)
        self.assert_error('Pinned SHA256 mismatch',m.build_component,'alpha',self.builder)
        self.assertFalse(m.target('alpha').exists())
        self.lock['components']['beta']['sources'][0]['md5']='0'*32; self.write_lock()
        m=db.Manager(self.base/'second-db',lock_dir=self.locks)
        self.assert_error('MD5 differs',m.build_component,'beta',self.builder)
        self.assertFalse(m.target('beta').exists())

    def test_record_sha256_policy_and_published_md5(self):
        self.lock['components']['alpha']['sources'][0]['verification']='record_sha256'
        self.lock['components']['beta']['sources'][0]['verification']='published_md5'; self.write_lock()
        self.m=db.Manager(self.root,lock_dir=self.locks)
        self.assertEqual(self.build()['state'],'ready')

    def test_finalization_crash(self):
        self.build(); self.m.ready.unlink()
        self.assertEqual(self.m.status()['state'],'finalization_pending')
        self.assertEqual(self.m.finalize()['state'],'ready')

    def test_publish_crash_after_rename_before_registration(self):
        self.m.initialize()
        original=db.atomic_json
        def interrupted(p,obj):
            if p == self.m.manifest and obj['components'].get('alpha'):
                raise OSError('simulated crash')
            original(p,obj)
        with patch.object(db,'atomic_json',side_effect=interrupted):
            with self.assertRaisesRegex(OSError,'simulated crash'): self.m.build_component('alpha',self.builder)
        self.assertEqual(self.m.status()['components']['alpha'],'published_unregistered')
        self.m.build_component('alpha',[sys.executable,'-c','raise Exception("must not run")'])
        self.assertEqual(self.m.status()['components']['alpha'],'valid')

    def test_publish_crash_before_rename(self):
        self.m.initialize()
        with patch.object(db.os,'rename',side_effect=OSError('simulated crash')):
            with self.assertRaisesRegex(OSError,'simulated crash'): self.m.build_component('alpha',self.builder)
        self.assertEqual(self.m.status()['components']['alpha'],'interrupted')
        self.assertTrue((self.m.stage('alpha')/db.RECEIPT).exists())
        self.m.build_component('alpha',[sys.executable,'-c','raise Exception("must not run")'])
        self.assertEqual(self.m.status()['components']['alpha'],'valid')

    def test_marker_and_receipt_tampering(self):
        self.build(); original=self.m.ready.read_bytes(); self.m.ready.write_text('{}')
        self.assert_error('Ready marker/manifest mismatch',self.m.status)
        self.m.ready.write_bytes(original)
        p=self.m.target('alpha')/db.RECEIPT; obj=json.loads(p.read_text()); obj['validated_at']='tampered'; p.write_text(json.dumps(obj))
        self.assert_error('Receipt fingerprint changed',self.m.status)

    def test_manual_component_recovery(self):
        self.build(); beta=(self.m.target('beta')/db.RECEIPT).read_bytes()
        self.assert_error('relocate DATABASE_READY',self.m.authorize_rebuild,'alpha')
        self.m.ready.rename(self.base/'old-ready')
        self.assert_error('manually relocated bundle',self.m.authorize_rebuild,'alpha')
        self.m.target('alpha').rename(self.base/'old-alpha')
        self.assert_error('Previously published bundle missing',self.m.status)
        self.assertEqual(self.m.authorize_rebuild('alpha')['components']['alpha'],'missing')
        self.m.build_component('alpha',self.builder); self.m.finalize()
        self.assertEqual((self.m.target('beta')/db.RECEIPT).read_bytes(),beta)
        self.assertTrue((self.base/'old-alpha').is_dir())
        self.assertEqual(len(json.loads(self.m.manifest.read_text())['recovery_history']),1)

    def test_no_finalize_incomplete(self):
        self.m.build_component('alpha',self.builder)
        self.assert_error('incomplete',self.m.finalize)
        self.assertFalse(self.m.ready.exists())

    def test_concurrent_process_lock(self):
        self.m.initialize()
        with self.m.guard(write=True):
            command=[sys.executable,'-c',
                     'import fcntl,os,sys; fd=os.open(sys.argv[1],os.O_RDONLY); '
                     'fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)',str(self.m.lockfile)]
            result=subprocess.run(command,capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0); self.assertIn('BlockingIOError',result.stderr)
            with self.assertRaises(db.BusyError): self.m.status()
        self.assertEqual(self.m.status()['state'],'preparing')

    def test_duplicate_key_and_overlap_lock(self):
        self.lock_path.write_text('{"schema_version":1,"schema_version":1}')
        self.assert_error('Duplicate JSON key',db.Manager,self.root,'v1',self.locks)
        self.lock['components']['beta']['path']='references/alpha/nested'; self.write_lock()
        self.assert_error('Overlapping',db.Manager,self.root,'v1',self.locks)

    def test_disabled_fixture_refuses_write(self):
        self.lock['build_enabled'] = False
        self.write_lock()
        self.m = db.Manager(self.root, lock_dir=self.locks)
        self.assertFalse(self.m.status()['build_enabled'])
        self.assert_error('Real preparation disabled', self.m.initialize)
        self.assertFalse(self.root.exists())

    def test_production_lock_enabled_and_cli_status(self):
        root=self.base/'prod'; m=db.Manager(root)
        self.assertTrue(m.status()['build_enabled'])
        self.assertTrue(all(s['verification'] == 'pinned_sha256' for c in m.components.values() for s in c['sources']))
        self.assertFalse(root.exists())
        for action, code in [('status',0),('verify',3)]:
            result=subprocess.run([sys.executable,str(SCRIPT),'--db-root',str(root),action],capture_output=True,text=True)
            self.assertEqual(result.returncode,code,result.stderr)
        self.assertFalse(root.exists())


if __name__ == '__main__':
    unittest.main()
