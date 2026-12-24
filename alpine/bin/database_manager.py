#!/usr/bin/env python3
"""006A: persistent reference release state. No network or Nextflow dependency.

Only trusted component builders may be passed to build-component. The manager
checks their receipts and bytes, not the biological validity of their claims.
"""
import argparse
import contextlib
import datetime
import fcntl
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile

SCHEMA = 1
MANIFEST = 'database-manifest.json'
READY = 'DATABASE_READY'
RECEIPT = 'component.json'
STAGE = 'stage.json'
HEX = re.compile(r'[0-9a-f]{64}\Z')
MD5 = re.compile(r'[0-9a-f]{32}\Z')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*\Z')
LOCK_DIR = Path(__file__).absolute().parent.parent / 'conf' / 'references'


class DatabaseError(Exception):
    pass


class BusyError(DatabaseError):
    pass


def require(condition, message):
    if not condition:
        raise DatabaseError(message)


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def canonical(obj):
    return (json.dumps(obj, sort_keys=True, indent=2, allow_nan=False) + '\n').encode()


def unique_dict(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f'Duplicate JSON key: {key}')
        result[key] = value
    return result


def parse(raw, label):
    try:
        return json.loads(raw, object_pairs_hook=unique_dict,
                          parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
    except (ValueError, UnicodeError) as e:
        raise DatabaseError(f'Invalid JSON-compatible YAML/JSON: {label}: {e}') from e


def present(path):
    return os.path.lexists(path)


def regular(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1,
            f'Not a regular independent file (links are prohibited): {path}')
    return s


def directory(path):
    require(stat.S_ISDIR(path.lstat().st_mode), f'Not a real directory: {path}')


def read_json(path):
    regular(path)
    raw = path.read_bytes()
    obj = parse(raw, path)
    require(isinstance(obj, dict), f'Expected JSON object: {path}')
    return obj, digest_bytes(raw)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path, obj):
    # Temp file is owned by this invocation only; never remove existing data.
    fd, tmp = tempfile.mkstemp(prefix='.manager-tmp-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(canonical(obj))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def hash_file(path, algorithm='sha256'):
    before = regular(path)
    h = hashlib.new(algorithm)
    with path.open('rb') as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b''):
            h.update(block)
    after = regular(path)
    require((before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
            (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns),
            f'File changed while hashing: {path}')
    return h.hexdigest()


def relative(value):
    require(isinstance(value, str) and value and '\\' not in value, f'Invalid relative path: {value!r}')
    p = PurePosixPath(value)
    require(not p.is_absolute() and all(x not in ('.', '..') for x in p.parts)
            and str(p) == value and all(NAME.fullmatch(x) for x in p.parts),
            f'Unsafe relative path: {value!r}')
    return p


def inspect_tree(base, allow_empty=False):
    """Return all regular files, rejecting links, unexpected special files, and empty dirs."""
    directory(base)
    result = {}
    def visit(p):
        entries = sorted(p.iterdir())
        require(entries or allow_empty, f'Unexpected empty directory: {p}')
        for item in entries:
            rel = item.relative_to(base).as_posix()
            relative(rel)
            s = item.lstat()
            if stat.S_ISDIR(s.st_mode):
                visit(item)
            else:
                result[rel] = regular(item)
    visit(base)
    return result


def load_lock(path, version):
    raw = path.read_bytes()
    lock = parse(raw, path)
    require(isinstance(lock, dict) and lock.get('schema_version') == SCHEMA and
            lock.get('reference_version') == version, 'Reference lock schema/version mismatch')
    require(type(lock.get('build_enabled')) is bool, 'Missing build_enabled flag')
    require(isinstance(lock.get('software'), dict) and lock['software'] and
            all(isinstance(v, str) and v for v in lock['software'].values()), 'Missing software versions')
    comps = lock.get('components')
    require(isinstance(comps, dict) and comps, 'Missing reference components')
    paths = []
    for name, comp in comps.items():
        require(NAME.fullmatch(name) and isinstance(comp, dict), f'Invalid component: {name}')
        p = relative(comp['path'])
        require(p.parts[0] not in (MANIFEST, READY) and all(p != x and p not in x.parents and x not in p.parents for x in paths),
                f'Overlapping/reserved component path: {p}')
        paths.append(p)
        require(isinstance(comp.get('version'), str) and comp['version'], f'Missing version: {name}')
        required = comp['required']
        require(isinstance(required, list) and len(set(required)) == len(required), f'Invalid required list: {name}')
        for f in required:
            relative(f)
        rules = comp.get('file_rules', [])
        require(required or rules, f'No data requirements: {name}')
        for rule in rules:
            require(isinstance(rule['glob'], str) and type(rule['min_count']) is int and rule['min_count'] > 0,
                    f'Invalid file rule: {name}')
        checks = comp['validation_checks']
        require(isinstance(checks, list) and checks and all(isinstance(c, str) and c for c in checks)
                and len(set(checks)) == len(checks), f'Invalid validation checks: {name}')
        seen = set()
        require(isinstance(comp['sources'], list) and comp['sources'], f'Missing sources: {name}')
        for source in comp['sources']:
            n = source['name']
            require(len(relative(n).parts) == 1 and n not in seen, f'Invalid source name: {n}')
            seen.add(n)
            require(source['url'].startswith('https://'), f'Non-HTTPS source: {n}')
            method = source['verification']
            require(method in ('pinned_sha256', 'pinned_md5', 'published_md5', 'pending_sha256', 'record_sha256'), f'Unknown checksum policy: {n}')
            if method == 'pinned_sha256':
                require(HEX.fullmatch(source['sha256']), f'Invalid SHA256: {n}')
                if 'md5' in source:
                    require(MD5.fullmatch(source['md5']), f'Invalid locked MD5: {n}')
                if 'checksum_sha256' in source:
                    require(HEX.fullmatch(source['checksum_sha256']), f'Invalid checksum sidecar SHA256: {n}')
            if method in ('pinned_md5', 'published_md5') or 'checksum_name' in source:
                check = source['checksum_name']
                require(len(relative(check).parts) == 1 and check not in seen and source['checksum_url'].startswith('https://'), f'Invalid checksum source: {n}')
                seen.add(check)
                require(isinstance(source['checksum_entry'], str), f'Missing checksum entry: {n}')
                if method == 'pinned_md5' or method == 'pinned_sha256':
                    require(MD5.fullmatch(source['md5']), f'Invalid MD5: {n}')
            require(not lock['build_enabled'] or method != 'pending_sha256', f'Unresolved checksum policy: {n}')
    return lock, digest_bytes(raw)


class Manager:
    def __init__(self, root, version='v1', lock_dir=LOCK_DIR):
        # Keep the supplied alias, never resolve it to an @-containing realpath.
        text = os.fspath(root)
        require(os.path.isabs(text) and os.path.normpath(text) == text and text != '/' and
                not any(c in text for c in '@,:\n\r\t ') and not text.startswith('//'),
                'DB_ROOT must be a normalized absolute @-free path without whitespace, comma or colon')
        require(re.fullmatch(r'v[1-9][0-9]*', version), 'Invalid DB_VERSION (expected v1, v2, ...)')
        self.root = Path(text)
        self.version = version
        path = Path(lock_dir) / (version + '.yaml')
        require(path.is_file(), f'Unsupported reference release: {version}')
        self.lock, self.fingerprint = load_lock(path, version)
        self.release = self.root / version
        self.manifest = self.release / MANIFEST
        self.ready = self.release / READY
        self.lockfile = self.root / ('.' + version + '.prepare.lock')
        self.components = self.lock['components']

    @contextlib.contextmanager
    def guard(self, write=False):
        if write:
            require(self.lock['build_enabled'], 'Real preparation disabled by reference lock; see build_blockers. No files changed.')
            self.root.mkdir(parents=True, exist_ok=True)
        # Read-only verification never creates a lock file. An absent lock is
        # safe for a sealed immutable release; no writer may change it normally.
        if not write and not present(self.lockfile):
            yield None
            return
        flags = (os.O_RDWR | os.O_CREAT if write else os.O_RDONLY) | os.O_NOFOLLOW
        fd = os.open(self.lockfile, flags, 0o600)
        try:
            require(stat.S_ISREG(os.fstat(fd).st_mode), f'Invalid lock: {self.lockfile}')
            try:
                fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise BusyError(f'Reference preparation active: {self.lockfile}; retry after the other job exits') from e
            yield fd
        finally:
            os.close(fd)

    def target(self, name):
        require(name in self.components, f'Unknown component: {name}')
        return self.release / self.components[name]['path']

    def stage(self, name):
        return self.release / '.staging' / name

    def new_manifest(self):
        return {'schema_version': SCHEMA, 'reference_version': self.version,
                'lock_sha256': self.fingerprint, 'reference_lock': self.lock,
                'phase': 'building', 'components': {}, 'recovery_history': [], 'created_at': now()}

    def load_manifest(self):
        m, sha = read_json(self.manifest)
        require(m.get('schema_version') == SCHEMA and m.get('reference_version') == self.version and
                m.get('lock_sha256') == self.fingerprint and m.get('reference_lock') == self.lock,
                f'Reference lock mismatch: {self.manifest}; preserve release, select correct version or relocate it manually')
        require(m.get('phase') in ('building', 'sealed') and isinstance(m.get('components'), dict) and
                set(m['components']) <= set(self.components) and isinstance(m.get('recovery_history'), list) and
                all(isinstance(x, str) and HEX.fullmatch(x) for x in m['components'].values()),
                f'Invalid manifest state: {self.manifest}')
        if m['phase'] == 'sealed':
            require(set(m['components']) == set(self.components), 'Sealed manifest has missing component records')
        return m, sha

    def stage_identity(self, name):
        return {'schema_version': SCHEMA, 'reference_version': self.version,
                'lock_sha256': self.fingerprint, 'component': name}

    def check_stage(self, name):
        p = self.stage(name)
        directory(p)
        ident, _ = read_json(p / STAGE)
        require(ident == self.stage_identity(name), f'Unrecognized interrupted stage: {p}')
        allowed = {STAGE, 'data', 'sources', 'validation.json', RECEIPT, 'build-work'}
        require({x.name for x in p.iterdir()} <= allowed, f'Unknown stage contents: {p}')
        for child in ('data', 'sources', 'build-work'):
            if present(p / child):
                inspect_tree(p / child, allow_empty=True)
        for child in ('validation.json', RECEIPT):
            if present(p / child):
                regular(p / child)
        return p

    def check_layout(self):
        # Traverse only the small namespace surrounding components. Component
        # contents and stages are validated separately. No symlink traversal.
        targets = {self.target(n).relative_to(self.release) for n in self.components}
        parents = {p for t in targets for p in t.parents if p != Path('.')}
        def visit(base):
            for item in base.iterdir():
                rel = item.relative_to(self.release)
                if rel in (Path(MANIFEST), Path(READY)):
                    regular(item)
                elif rel == Path('.staging'):
                    directory(item)
                    for stage in item.iterdir():
                        require(stage.name in self.components, f'Unknown staging directory: {stage}')
                        self.check_stage(stage.name)
                elif rel in targets:
                    directory(item)
                elif rel in parents:
                    directory(item)
                    visit(item)
                else:
                    raise DatabaseError(f'Unknown file or directory: {item}; inspect and relocate manually; nothing deleted')
        visit(self.release)

    def component_error(self, name, message):
        return DatabaseError(f'Component {name}: {message}. Affected bundle: {self.target(name)}. '
                             f'Stop all analyses/builds; inspect REFERENCE_DATABASES.md recovery instructions. '
                             'No files automatically deleted.')

    def data_requirements(self, name, files):
        spec = self.components[name]
        data = {f[5:]: s for f, s in files.items() if f.startswith('data/')}
        require(data and all(s.st_size > 0 for s in data.values()), 'Empty data or zero-byte data file')
        for f in spec['required']:
            require(f in data, f'Missing required data file: {f}')
        for rule in spec.get('file_rules', []):
            matched = [f for f in data if fnmatch.fnmatchcase(f, rule['glob'])]
            require(len(matched) >= rule['min_count'] and (not rule.get('all_data_files_match') or len(matched) == len(data)),
                    f'File rule failed: {rule}')
        expected_sources = {s['name'] for s in spec['sources']}
        expected_sources.update(s['checksum_name'] for s in spec['sources'] if 'checksum_name' in s)
        actual_sources = {f[8:] for f in files if f.startswith('sources/')}
        require(actual_sources == expected_sources, f'Source inventory mismatch; expected {sorted(expected_sources)}')
        require(all(files['sources/' + f].st_size > 0 for f in actual_sources), 'Empty source file')
        require(set(files) <= ({'validation.json', STAGE} | {'data/' + f for f in data} |
                               {'sources/' + f for f in actual_sources}), 'Unexpected bundle file')
        require('validation.json' in files and STAGE in files, 'Missing validation/stage identity')

    def validation(self, name, bundle):
        report, _ = read_json(bundle / 'validation.json')
        require(report.get('component') == name and report.get('lock_sha256') == self.fingerprint and
                report.get('software') == self.lock['software'], 'Builder validation identity/software mismatch')
        checks = report.get('checks')
        require(isinstance(checks, dict) and all(checks.get(c) is True for c in self.components[name]['validation_checks']),
                'Required builder functional validation missing or failed')
        require(isinstance(report.get('container_sha256'), str) and HEX.fullmatch(report['container_sha256']),
                'Builder must record container SHA256')
        return report

    def verify_sources(self, name, bundle, hashes):
        for source in self.components[name]['sources']:
            f = source['name']; p = bundle / 'sources' / f
            method = source['verification']
            if method == 'pinned_sha256':
                require(hashes['sources/' + f] == source['sha256'], f'Pinned SHA256 mismatch: {f}')
            if method in ('pinned_md5', 'published_md5') or (method == 'pinned_sha256' and 'checksum_name' in source):
                matches = []
                for line in (bundle / 'sources' / source['checksum_name']).read_text().splitlines():
                    fields = line.split(maxsplit=1)
                    if len(fields) == 2 and fields[1].lstrip('*').removeprefix('./') == source['checksum_entry']:
                        matches.append(fields[0].lower())
                require(len(matches) == 1 and MD5.fullmatch(matches[0]), f'Missing/ambiguous published MD5: {f}')
                if method in ('pinned_md5', 'pinned_sha256'):
                    require(matches[0] == source['md5'], f'Published MD5 differs from lock: {f}')
                if method != 'pinned_sha256':
                    require(hash_file(p, 'md5') == matches[0], f'MD5 mismatch: {f}')
                if 'checksum_sha256' in source:
                    require(hashes['sources/' + source['checksum_name']] == source['checksum_sha256'], f'Checksum sidecar SHA256 mismatch: {f}')
            elif method != 'pinned_sha256':
                require(method == 'record_sha256', f'Unresolved source checksum policy: {f}')

    def check_bundle(self, name, bundle, full=False):
        try:
            files = inspect_tree(bundle)
            require(RECEIPT in files, 'Missing component receipt')
            files.pop(RECEIPT)
            r, fingerprint = read_json(bundle / RECEIPT)
            require(r.get('identity') == self.stage_identity(name) and r.get('version') == self.components[name]['version'], 'Component identity mismatch')
            ident, _ = read_json(bundle / STAGE)
            require(ident == self.stage_identity(name), 'Stage identity mismatch')
            self.data_requirements(name, files)
            self.validation(name, bundle)
            records = r.get('files')
            require(isinstance(records, dict) and set(records) == set(files), 'File inventory changed')
            for f, s in files.items():
                rec = records[f]
                require(isinstance(rec, dict) and isinstance(rec.get('sha256'), str) and HEX.fullmatch(rec['sha256']) and
                        rec.get('size') == s.st_size, f'File size/record mismatch: {f}')
                # Full verification can diagnose harmless timestamp changes;
                # it does not rewrite or bless a changed immutable manifest.
                if full:
                    require(hash_file(bundle / f) == rec['sha256'], f'SHA256 mismatch: {f}')
                else:
                    require(rec.get('mtime_s') == s.st_mtime_ns // 1_000_000_000, f'Modification time changed: {f}; run full verify')
            if full:
                self.verify_sources(name, bundle, {f: r['files'][f]['sha256'] for f in files})
            return fingerprint
        except (OSError, ValueError, KeyError, TypeError, DatabaseError) as e:
            raise self.component_error(name, str(e)) from e

    def _inspect(self, full=False, recovery=None):
        result = {'reference_version': self.version, 'release': str(self.release), 'lock_sha256': self.fingerprint,
                  'build_enabled': self.lock['build_enabled'], 'components': {}, 'state': 'missing'}
        if not present(self.release):
            return result | {'components': {n: 'missing' for n in self.components}}, None
        directory(self.release)
        if not present(self.manifest):
            require(not any(self.release.iterdir()), f'Unrecognized nonempty release: {self.release}; inspect and relocate manually')
            return result | {'components': {n: 'missing' for n in self.components}}, None
        m, sha = self.load_manifest()
        self.check_layout()
        ready_present = present(self.ready)
        if ready_present:
            marker, _ = read_json(self.ready)
            require(m['phase'] == 'sealed' and marker == {'schema_version': SCHEMA, 'manifest_sha256': sha, 'lock_sha256': self.fingerprint},
                    f'Ready marker/manifest mismatch: {self.ready}; stop and inspect manually')
        for name in self.components:
            target = self.target(name); stage = self.stage(name)
            recorded = m['components'].get(name)
            if name == recovery:
                require(recorded and not present(target) and not present(stage),
                        f'Recovery requires recorded component {name} and manually relocated bundle/stage')
                result['components'][name] = 'authorized_missing'
                continue
            if present(target):
                require(not present(stage), f'Conflicting stage and published bundle: {name}')
                # Published but unregistered means interruption between rename
                # and manifest write. Always fully hash before adopting it.
                fp = self.check_bundle(name, target, full=full or not recorded)
                if recorded:
                    require(fp == recorded, str(self.component_error(name, 'Receipt fingerprint changed')))
                    result['components'][name] = 'valid'
                else:
                    require(m['phase'] == 'building', f'Unregistered component in sealed release: {name}')
                    result['components'][name] = 'published_unregistered'
            elif recorded or m['phase'] == 'sealed':
                raise self.component_error(name, 'Previously published bundle missing')
            elif present(stage):
                self.check_stage(name)
                result['components'][name] = 'interrupted'
            else:
                result['components'][name] = 'missing'
        if ready_present:
            require(all(x == 'valid' for x in result['components'].values()), 'Ready release has incomplete components')
            result['state'] = 'ready'
            result['manifest_sha256'] = sha
        elif m['phase'] == 'sealed':
            result['state'] = 'finalization_pending'
        else:
            result['state'] = 'preparing'
        return result, m

    def status(self, full=False):
        with self.guard():
            return self._inspect(full)[0]

    def _initialize(self):
        result, m = self._inspect()
        if m is None:
            self.release.mkdir(exist_ok=True)
            atomic_json(self.manifest, self.new_manifest())
        return self._inspect()[0]

    def initialize(self):
        with self.guard(write=True):
            return self._initialize()

    def build_component(self, name, command):
        require(name in self.components, f'Unknown component: {name}')
        require(command, 'Missing trusted component builder command')
        with self.guard(write=True) as lock_fd:
            self._initialize()
            result, m = self._inspect()
            if result['components'][name] == 'valid':
                return result  # never call builder on already validated data
            require(m['phase'] == 'building', 'Cannot build into a sealed release')
            target = self.target(name)
            if result['components'][name] == 'published_unregistered':
                m['components'][name] = self.check_bundle(name, target, full=True)
                atomic_json(self.manifest, m)
                return self._inspect()[0]
            stage = self.stage(name)
            if not present(stage):
                stage.parent.mkdir(exist_ok=True)
                stage.mkdir()
                atomic_json(stage / STAGE, self.stage_identity(name))
            self.check_stage(name)
            already_receipted = present(stage / RECEIPT)
            if not already_receipted:
                for sub in ('data', 'sources'):
                    (stage / sub).mkdir(exist_ok=True)
                env = dict(os.environ, REFERENCE_COMPONENT=name, REFERENCE_STAGE=str(stage),
                           REFERENCE_LOCK_SHA256=self.fingerprint, REFERENCE_VERSION=self.version)
                # The external builder must resume its own recognized partial files.
                # The release lock is held for the entire invocation, including validation.
                subprocess.run(command, env=env, check=True, stdout=sys.stderr, pass_fds=(lock_fd,))
                files = inspect_tree(stage)
                self.data_requirements(name, files)
                self.validation(name, stage)
                records = {f: {'size': s.st_size, 'mtime_s': s.st_mtime_ns // 1_000_000_000,
                               'sha256': hash_file(stage / f)} for f, s in files.items()}
                self.verify_sources(name, stage, {f: r['sha256'] for f, r in records.items()})
                atomic_json(stage / RECEIPT, {'identity': self.stage_identity(name), 'version': self.components[name]['version'],
                                              'files': records, 'validated_at': now()})
            fp = self.check_bundle(name, stage, full=already_receipted)
            target.parent.mkdir(parents=True, exist_ok=True)
            require(not present(target), f'Refusing to overwrite {target}')
            os.rename(stage, target)
            sync_dir(stage.parent)
            sync_dir(target.parent)
            m['components'][name] = fp
            atomic_json(self.manifest, m)
            return self._inspect()[0]

    def finalize(self):
        with self.guard(write=True):
            result, m = self._inspect(full=True)
            if result['state'] == 'ready':
                return result
            require(m is not None and all(s in ('valid', 'published_unregistered') for s in result['components'].values()),
                    'Cannot finalize: incomplete reference components')
            for n, s in result['components'].items():
                if s == 'published_unregistered':
                    m['components'][n] = self.check_bundle(n, self.target(n), full=True)
            if m['phase'] != 'sealed':
                m['phase'] = 'sealed'
                m['sealed_at'] = now()
                atomic_json(self.manifest, m)
            _, sha = self.load_manifest()
            atomic_json(self.ready, {'schema_version': SCHEMA, 'manifest_sha256': sha, 'lock_sha256': self.fingerprint})
            return self._inspect()[0]

    def authorize_rebuild(self, name):
        """Manual recovery only. User must move marker AND affected bundle first."""
        require(name in self.components, f'Unknown component: {name}')
        with self.guard(write=True):
            require(present(self.manifest) and not present(self.ready), 'Manually relocate DATABASE_READY before authorizing recovery')
            result, m = self._inspect(full=True, recovery=name)
            require(m is not None and name in m['components'], 'No recorded component to recover')
            old = m['components'].pop(name)
            m['recovery_history'].append({'component': name, 'previous_receipt_sha256': old,
                                          'previous_manifest_sha256': digest_bytes(self.manifest.read_bytes()), 'authorized_at': now()})
            m['phase'] = 'building'
            m.pop('sealed_at', None)
            atomic_json(self.manifest, m)
            return self._inspect()[0]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db-root', required=True)
    p.add_argument('--db-version', default='v1')
    sub = p.add_subparsers(dest='action', required=True)
    for action in ('status', 'verify', 'initialize', 'finalize'):
        sub.add_parser(action)
    b = sub.add_parser('build-component')
    b.add_argument('component')
    b.add_argument('command', nargs=argparse.REMAINDER)
    r = sub.add_parser('authorize-rebuild')
    r.add_argument('component')
    args = p.parse_args(argv)
    try:
        mgr = Manager(args.db_root, args.db_version)
        if args.action == 'status':
            result = mgr.status()
        elif args.action == 'verify':
            result = mgr.status(full=True)
        elif args.action == 'build-component':
            cmd = args.command[1:] if args.command[:1] == ['--'] else args.command
            result = mgr.build_component(args.component, cmd)
        elif args.action == 'authorize-rebuild':
            result = mgr.authorize_rebuild(args.component)
        else:
            result = getattr(mgr, args.action)()
        print(json.dumps(result, indent=2, sort_keys=True))
        # Status reports missing/preparing as ordinary states; verify is a gate.
        return 3 if args.action == 'verify' and result['state'] != 'ready' else 0
    except BusyError as e:
        print(f'BUSY: {e}', file=sys.stderr)
        return 4
    except (DatabaseError, OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as e:
        print(f'ERROR: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
