"""No-network unit tests for the 006B-1 candidate acquisition path."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from fixture_paths import safe_temporary_directory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
import reference_source_audit as a
from database_manager import Manager, DatabaseError


def make_tar(members, gz=True):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz' if gz else 'w') as tf:
        for name, payload in members:
            info = tarfile.TarInfo(name)
            if payload is None:
                info.type = tarfile.SYMTYPE; info.linkname = '/etc/passwd'; tf.addfile(info)
            else:
                info.size = len(payload); tf.addfile(info, io.BytesIO(payload))
    return out.getvalue()


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = safe_temporary_directory(); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'db'; self.locks = self.base / 'locks'; self.locks.mkdir()
        self.archive = make_tar([('db/toy.dmnd', b'toy database')])
        self.md5 = hashlib.md5(self.archive).hexdigest()
        self.source = {'name': 'toy.tar.gz', 'url': 'https://example.invalid/toy.tar.gz',
                       'verification': 'pending_sha256', 'audit_md5': self.md5,
                       'audit_md5_evidence': 'synthetic fixture'}
        self.spec = {'schema_version': 1, 'reference_version': 'v1', 'build_enabled': False,
                     'software': {'bowtie2': '2.5.5'}, 'components': {'uniref90': {
                         'path': 'humann/uniref90', 'version': 'toy', 'required': ['toy.dmnd'],
                         'sources': [self.source], 'validation_checks': ['test']}}}
        self.write_lock()

    def write_lock(self):
        (self.locks/'v1.yaml').write_text(json.dumps(self.spec))
        self.m = Manager(self.root, lock_dir=self.locks)

    def download(self, args, capture=False):
        if '--head' in args:
            return b'HTTP/2 200\r\ncontent-length: 123\r\n\r\n'
        p = Path(args[args.index('--output')+1]); p.write_bytes(self.archive)

    def test_probe_read_only(self):
        with patch.object(a, 'curl', self.download):
            result = a.probe(self.m, 'uniref90')
        self.assertEqual(result['sources'][0]['expected_md5'], self.md5)
        self.assertFalse(self.root.exists())

    def test_first_audit_and_reuse_without_download(self):
        with patch.object(a, 'curl', self.download):
            result = a.audit(self.m, 'uniref90')
        self.assertTrue(result['candidate_only']); self.assertEqual(result['archive_member_count'], 1)
        self.assertEqual(result['sources'][0]['sha256'], hashlib.sha256(self.archive).hexdigest())
        self.assertFalse(self.m.release.exists()); self.assertFalse(self.m.lockfile.exists())
        self.assertEqual(self.m.status()['state'], 'missing')
        with patch.object(a, 'curl', side_effect=AssertionError('network reused')):
            self.assertEqual(a.audit(self.m, 'uniref90'), result)

    def test_md5_mismatch_no_receipt(self):
        self.source['audit_md5'] = 'a'*32; self.write_lock()
        with patch.object(a, 'curl', self.download), self.assertRaisesRegex(DatabaseError, 'MD5 mismatch'):
            a.audit(self.m, 'uniref90')
        path = self.root/'.v1-source-audit/uniref90'
        self.assertTrue((path/'sources/toy.tar.gz').exists())
        self.assertFalse((path/'audit.json').exists())
        self.assertFalse(self.m.release.exists())

    def test_unpinned_report_distinguishes_no_authentication(self):
        del self.source['audit_md5']; del self.source['audit_md5_evidence']; self.write_lock()
        with patch.object(a, 'curl', self.download):
            report = a.audit(self.m, 'uniref90')
        self.assertEqual(report['sources'][0]['evidence'], 'observed_sha256_only')
        self.assertIsNone(report['sources'][0]['expected_md5'])

    def test_completed_audit_missing_source_stops(self):
        with patch.object(a, 'curl', self.download):
            a.audit(self.m, 'uniref90')
        (self.root/'.v1-source-audit/uniref90/sources/toy.tar.gz').unlink()
        with patch.object(a, 'curl', side_effect=AssertionError('must not redownload')), self.assertRaisesRegex(DatabaseError, 'inventory changed'):
            a.audit(self.m, 'uniref90')

    def test_changed_candidate_identity_stops(self):
        with patch.object(a, 'curl', self.download):
            a.audit(self.m, 'uniref90')
        self.spec['software']['bowtie2'] = '2.5.6'; self.write_lock()
        with self.assertRaisesRegex(DatabaseError, 'changed candidate'):
            a.audit(self.m, 'uniref90')

    def test_checksum_manifest_strict(self):
        src = {'name': 'toy.tar', 'checksum_entry': 'toy.tar', 'verification': 'pinned_md5', 'md5': self.md5}
        raw = (self.md5 + '  ./toy.tar\n').encode()
        self.assertEqual(a.checksum_text(raw, src), self.md5)
        for bad in (raw+raw, b'0'*32+b'  toy.tar\n', b'not a manifest'):
            with self.assertRaises(DatabaseError):
                a.checksum_text(bad, src)

    def test_archive_rejects_links_traversal_duplicates(self):
        for members in [[('../escape', b'a')], [('bad', None)], [('a/toy', b'a'), ('b/toy', b'b')], [('empty', b'')]]:
            p = self.base/'archive.tar.gz'; p.write_bytes(make_tar(members))
            with self.assertRaises(DatabaseError):
                a.archive_inventory(p)

    def test_truncated_gzip_fails(self):
        p = self.base/'archive.tar.gz'; p.write_bytes(self.archive[:-8])
        with self.assertRaises((EOFError, OSError, tarfile.TarError)):
            a.archive_inventory(p)

    def test_layout_mismatch(self):
        with self.assertRaisesRegex(DatabaseError, 'missing'):
            a.check_layout('uniref90', self.spec['components']['uniref90'], {'unexpected.dmnd': 3})
        with self.assertRaisesRegex(DatabaseError, 'Unexpected UniRef'):
            a.check_layout('uniref90', self.spec['components']['uniref90'], {'toy.dmnd': 3, 'extra': 2})

    def test_phix_accession_and_length(self):
        p = self.base/'phix.fa'; p.write_text('>NC_001422.1 test\n'+'A'*5386+'\n')
        self.assertEqual(a.fasta_inventory(p, True)['bases'], 5386)
        p.write_text('>wrong\n'+'A'*5386+'\n')
        with self.assertRaisesRegex(DatabaseError, 'PhiX accession'):
            a.fasta_inventory(p, True)

    def test_resume_pinned_partial_and_refuse_unknown(self):
        p = self.base/'x.part'; p.write_bytes(b'partial')
        with patch.object(a, 'curl', side_effect=AssertionError('must not download')), self.assertRaisesRegex(DatabaseError, 'relocate'):
            a.fetch(self.base, 'x', 'https://example.invalid/x', False)
        self.assertEqual(p.read_bytes(), b'partial')
        def resume(args, capture=False):
            self.assertIn('--continue-at', args)
            with p.open('ab') as f: f.write(b'complete')
        with patch.object(a, 'curl', resume):
            result = a.fetch(self.base, 'x', 'https://example.invalid/x', True)
        self.assertEqual(result.read_bytes(), b'partialcomplete'); self.assertFalse(p.exists())

    def test_failed_download_preserves_partial(self):
        def fail(args, capture=False):
            (self.base/'x.part').write_bytes(b'part')
            raise subprocess.CalledProcessError(18, 'curl')
        with patch.object(a, 'curl', fail), self.assertRaises(subprocess.CalledProcessError):
            a.fetch(self.base, 'x', 'https://example.invalid/x', True)
        self.assertFalse((self.base/'x').exists()); self.assertTrue((self.base/'x.part').exists())

    def test_symlink_source_rejected(self):
        (self.base/'real').write_text('test'); (self.base/'x').symlink_to(self.base/'real')
        with self.assertRaises(DatabaseError):
            a.fetch(self.base, 'x', 'https://example.invalid/x', True)


if __name__ == '__main__':
    unittest.main()
