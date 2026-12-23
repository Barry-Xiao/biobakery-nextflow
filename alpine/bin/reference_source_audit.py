#!/usr/bin/env python3
"""006B-1: probe/acquire candidate sources, NOT publish a reference release.

All large files stay on Alpine. The existing manager remains write-disabled.
The candidate report proposes observed SHA256s; it is not a production lock.
"""
import argparse
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile

from database_manager import (Manager, DatabaseError, BusyError, atomic_json,
                              regular, directory, present, require, relative,
                              read_json, sync_dir, canonical, MD5)

CURL = ['curl', '--disable', '--silent', '--show-error', '--fail', '--location',
        '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '45',
        '--retry', '2', '--retry-delay', '5']
SMALL_LIMIT = 2 * 1024 * 1024


def curl(args, *, capture=False):
    return subprocess.run(CURL + args, check=True, stdout=subprocess.PIPE if capture else sys.stderr,
                          stderr=sys.stderr).stdout


def checksum_text(raw, source):
    hits = []
    for line in raw.decode('ascii').splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) == 2 and fields[1].lstrip('*').removeprefix('./') == source['checksum_entry']:
            hits.append(fields[0].lower())
    require(len(hits) == 1 and MD5.fullmatch(hits[0]), f"Missing/ambiguous upstream MD5: {source['name']}")
    if source['verification'] == 'pinned_md5':
        require(hits[0] == source['md5'], f"Upstream MD5 differs from pinned value: {source['name']}")
    return hits[0]


def expected_md5(source, sidecar=None):
    if 'checksum_url' in source:
        require(sidecar is not None, 'Missing upstream checksum file')
        return checksum_text(sidecar, source), 'upstream_checksum_file'
    if 'audit_md5' in source:
        require(MD5.fullmatch(source['audit_md5']) and source.get('audit_md5_evidence'), 'Invalid audit MD5 policy')
        return source['audit_md5'], 'developer_published_md5'
    return None, 'observed_sha256_only'


def probe(mgr, name):
    rows = []
    for source in mgr.components[name]['sources']:
        # HEAD is only an availability/TLS diagnostic, not proof of content.
        # EFetch small FASTA is checked later with actual GET in audit mode.
        row = {'name': source['name'], 'url': source['url']}
        if source['name'] == 'NC_001422.1.fasta':
            raw = curl(['--max-time', '120', '--max-filesize', str(SMALL_LIMIT), '--url', source['url']], capture=True)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / source['name']; path.write_bytes(raw)
                row['fasta'] = fasta_inventory(path, True)
                row['observed_sha256'] = hash_pair(path)['sha256']
        else:
            headers = curl(['--head', '--max-time', '120', '--url', source['url']], capture=True)
            row['head_last_headers'] = headers.decode('latin1').replace('\r', '').strip().split('\n\n')[-1]
        sidecar = None
        if 'checksum_url' in source:
            sidecar = curl(['--max-time', '120', '--max-filesize', str(SMALL_LIMIT), '--url', source['checksum_url']], capture=True)
        md5, evidence = expected_md5(source, sidecar)
        row.update(expected_md5=md5, evidence=evidence)
        rows.append(row)
    return {'component': name, 'mode': 'probe', 'lock_sha256': mgr.fingerprint, 'sources': rows}


def hash_pair(path):
    before = regular(path)
    require(before.st_size > 0, f'Empty file: {path}')
    sha, md5 = hashlib.sha256(), hashlib.md5()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b''):
            sha.update(block); md5.update(block)
    after = regular(path)
    require((before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
            (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns), f'Changed while hashing: {path}')
    return {'size': before.st_size, 'sha256': sha.hexdigest(), 'md5': md5.hexdigest()}


def fetch(directory_path, filename, url, resumable, small=False):
    relative(filename)
    require('/' not in filename, 'Source filename must be a basename')
    dest = directory_path / filename
    part = directory_path / (filename + '.part')
    if present(dest):
        regular(dest)
        require(not present(part), f'Both final and partial exist: {dest}; inspect manually')
        return dest
    args = ['--url', url, '--output', str(part)]
    if small:
        args += ['--max-filesize', str(SMALL_LIMIT), '--max-time', '120']
    else:
        args += ['--speed-time', '180', '--speed-limit', '1024']
    if present(part):
        s = regular(part)
        if s.st_size:
            require(resumable, f'Unpinned or small interrupted source {part}; relocate this partial file before retrying. Nothing deleted.')
            args += ['--continue-at', '-']
    print(f'GET {url} -> {part}', file=sys.stderr, flush=True)
    curl(args)
    require(regular(part).st_size > 0, f'Empty download: {part}')
    with part.open('rb') as f:
        os.fsync(f.fileno())
    require(not present(dest), f'Unexpected existing file: {dest}')
    os.rename(part, dest)
    sync_dir(directory_path)
    return dest


def archive_inventory(path):
    """Stream entries; never extract, follow links, or deserialize a pickle."""
    entries = {}
    opener = gzip.open if path.name.endswith('.gz') else open
    with opener(path, 'rb') as raw:
        with tarfile.open(fileobj=raw, mode='r|') as tf:
            for member in tf:
                p = PurePosixPath(member.name)
                require(not p.is_absolute() and '..' not in p.parts and '\\' not in member.name,
                        f'Unsafe tar entry: {member.name}')
                if member.isdir():
                    continue
                require(member.isfile() and p.name and member.size > 0,
                        f'Unsupported/empty tar entry: {member.name}')
                relative(p.name)
                require(p.name not in entries, f'Duplicate flattened basename: {p.name}')
                entries[p.name] = member.size
        # Consume gzip trailer and check CRC, even if tar ended before gzip EOF.
        for _ in iter(lambda: raw.read(4 * 1024 * 1024), b''):
            pass
    require(entries, f'Empty archive: {path}')
    return entries


def fasta_inventory(path, phix=False):
    opener = gzip.open if path.name.endswith('.gz') else open
    counts = {}; token = None
    with opener(path, 'rt', encoding='ascii') as f:
        for raw in f:
            line = raw.strip()
            if not line:
                continue
            if line.startswith('>'):
                token = line[1:].split()[0]
                require(token not in counts, f'Duplicate FASTA identifier: {token}')
                counts[token] = 0
            else:
                require(token is not None and re.fullmatch('[ACGTRYSWKMBDHVNacgtryswkmbdhvn]+', line), f'Invalid FASTA: {path}')
                counts[token] += len(line)
    require(counts and all(counts.values()), f'Empty FASTA sequence: {path}')
    bases = sum(counts.values())
    if phix:
        require(counts == {'NC_001422.1': 5386}, f'Unexpected PhiX accession/length: {counts}')
    else:
        require(len(counts) >= 24 and bases >= 3_000_000_000, f'Unexpected assembly size: {path}, {len(counts)}, {bases}')
    return {'sequence_count': len(counts), 'bases': bases, 'example_accessions': list(counts)[:5]}


def check_layout(name, spec, entries):
    """Candidate layout check only; full data validation belongs to 006B-2."""
    import fnmatch
    required = set(spec['required'])
    if name == 'metaphlan':
        required.discard('mpa_latest')  # generated offline during build
    missing = required - entries.keys()
    require(not missing, f'Archive layout mismatch for {name}: missing {sorted(missing)}; examples {sorted(entries)[:15]}')
    for rule in spec.get('file_rules', []):
        matches = [p for p in entries if fnmatch.fnmatchcase(p, rule['glob'])]
        require(len(matches) >= rule['min_count'] and (not rule.get('all_data_files_match') or len(matches) == len(entries)),
                f'Archive file rule failed for {name}: {rule}; examples {sorted(entries)[:15]}')
    if name == 'uniref90':
        require(set(entries) == required, f'Unexpected UniRef files: {sorted(entries)}')


def audit(mgr, name):
    require(not mgr.lock['build_enabled'], 'Candidate audit is only for a disabled, not-yet-approved release')
    # Entirely outside release v1. Each component has its own stable lock.
    mgr.root.mkdir(parents=True, exist_ok=True)
    cache = mgr.root / f'.{mgr.version}-source-audit'
    cache.mkdir(exist_ok=True); directory(cache)
    lockfile = cache / (name + '.lock')
    fd = os.open(lockfile, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        regular(lockfile)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise BusyError(f'Source audit already active: {name}') from e
        base = cache / name; spec = mgr.components[name]
        ident = {'component': name, 'lock_sha256': mgr.fingerprint, 'sources': spec['sources']}
        if not present(base):
            base.mkdir(); atomic_json(base / 'identity.json', ident)
        directory(base)
        require(read_json(base / 'identity.json')[0] == ident, f'Unknown or changed candidate audit: {base}; preserve and inspect manually')
        prior = read_json(base / 'audit.json')[0] if present(base / 'audit.json') else None
        source_dir = base / 'sources'
        if prior is None:
            source_dir.mkdir(exist_ok=True)
        directory(source_dir)
        require({p.name for p in base.iterdir()} <= {'identity.json', 'sources', 'audit.json'}, f'Unexpected candidate files: {base}')
        names = {s['name'] for s in spec['sources']} | {s['checksum_name'] for s in spec['sources'] if 'checksum_name' in s}
        require({p.name for p in source_dir.iterdir()} <= names | {n + '.part' for n in names}, f'Unexpected source files: {source_dir}')
        for p in source_dir.iterdir():
            regular(p)
        if prior is not None:
            require({p.name for p in source_dir.iterdir()} == names, 'Previously audited source inventory changed; stop and inspect, no automatic replacement')
        rows, entries, fasta = [], {}, {}
        for s in spec['sources']:
            sidecar = None; sidecar_record = None
            if 'checksum_url' in s:
                checksum = fetch(source_dir, s['checksum_name'], s['checksum_url'], False, small=True)
                require(checksum.stat().st_size <= SMALL_LIMIT, f'Checksum file unexpectedly large: {checksum}')
                sidecar = checksum.read_bytes(); sidecar_record = hash_pair(checksum)
            md5, evidence = expected_md5(s, sidecar)
            path = fetch(source_dir, s['name'], s['url'], bool(md5 or s['verification'] == 'pinned_sha256'))
            row = {'name': s['name'], 'url': s['url'], **hash_pair(path), 'expected_md5': md5, 'evidence': evidence}
            if md5:
                require(row['md5'] == md5, f'MD5 mismatch: {path}; preserve for inspection, do not use')
            if s['verification'] == 'pinned_sha256':
                require(row['sha256'] == s['sha256'], f'SHA256 mismatch: {path}')
            if sidecar_record:
                row['checksum_file'] = {'name': s['checksum_name'], 'url': s['checksum_url'], **sidecar_record}
            if name == 'host':
                fasta[s['name']] = fasta_inventory(path, s['name'] == 'NC_001422.1.fasta')
            else:
                inv = archive_inventory(path)
                require(not entries.keys() & inv.keys(), f'Conflicting archive basenames: {path}')
                entries.update(inv)
                row['archive_members'] = len(inv)
                row['unpacked_bytes'] = sum(inv.values())
                row['example_members'] = sorted(inv)[:12]
            rows.append(row)
        if name != 'host':
            check_layout(name, spec, entries)
        require({p.name for p in source_dir.iterdir()} == names, 'Partial or missing source remains')
        report = {'component': name, 'mode': 'audit', 'lock_sha256': mgr.fingerprint,
                  'sources': rows, 'fasta': fasta, 'archive_member_count': len(entries),
                  'unpacked_bytes': sum(entries.values()), 'candidate_only': True}
        if prior is not None:
            require(prior == report, f'Previously audited candidate changed: {base}; do not overwrite record')
        else:
            atomic_json(base / 'audit.json', report)
        return report
    finally:
        os.close(fd)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db-root', required=True); p.add_argument('--db-version', default='v1')
    p.add_argument('--component', required=True); p.add_argument('--mode', choices=['probe', 'audit'], required=True)
    a = p.parse_args()
    try:
        m = Manager(a.db_root, a.db_version)
        require(a.component in m.components, f'Unknown component: {a.component}')
        result = (probe if a.mode == 'probe' else audit)(m, a.component)
        sys.stdout.buffer.write(canonical(result)); return 0
    except (DatabaseError, OSError, ValueError, EOFError, tarfile.TarError, subprocess.CalledProcessError) as e:
        print(f'ERROR: {e}', file=sys.stderr); return 2


if __name__ == '__main__':
    sys.exit(main())
