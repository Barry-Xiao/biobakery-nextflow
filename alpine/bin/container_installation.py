#!/usr/bin/env python3
"""Release-driven build evidence and local managed installation verification.

This is local installation provenance, not a signature or a remote attestation.
The installing account and administrators of the shared storage are trusted.
The original approved SIF remains usable without any installation sidecar.
"""
import re
from pathlib import Path
import database_manager as db
import launcher_preflight as lp


def manifest_path(image):
    return Path(str(image) + '.installation.json')


def lock_path(image):
    return Path(str(image) + '.prepare.lock')


def role_path(directory, record, role):
    return directory / record['records'][role]


def plan(directory, record):
    lp.require({'build_definition', 'build_plan'} <= set(record['records']),
               'Selected release has no managed build specification')
    spec = db.read_json(role_path(directory, record, 'build_plan'))[0]
    lp.require(spec.get('schema_version') == 1 and
               re.fullmatch(r'/opt/[A-Za-z0-9_-]+', spec.get('prefix', '')) and
               set(spec.get('version_commands', {})) == set(record['software']) and
               bool(spec.get('test_markers')), 'Invalid release build plan')
    lp.require(type(spec.get('min_build_free_gib')) is int and spec['min_build_free_gib'] > 0,
               'Invalid minimum build scratch requirement')
    res = spec['resources']
    lp.require(set(res) == {'cpus', 'memory_gib', 'time_minutes'} and
               all(type(v) is int and v > 0 for v in res.values()) and
               res['time_minutes'] <= 1440 and res['memory_gib'] <= 250,
               'Invalid container build resources')
    return spec


def explicit(text):
    lines = [s.strip() for s in text.splitlines() if s.strip() and not s.startswith('#')]
    lp.require(lines.count('@EXPLICIT') == 1, 'Invalid explicit Conda inventory')
    entries = [s for s in lines if s != '@EXPLICIT']
    lp.require(len(entries) == len(set(entries)), 'Duplicate Conda inventory entry')
    return sorted(entries)


def checksums(directory, record):
    lines = role_path(directory, record, 'executable_checksums').read_text().splitlines()
    names = []
    for line in lines:
        match = re.fullmatch(r'[0-9a-f]{64}  ([A-Za-z0-9_.+-]+)', line)
        lp.require(match is not None and match[1] not in ('.', '..'), 'Invalid executable checksum inventory')
        names.append(match[1])
    lp.require(bool(names) and len(names) == len(set(names)), 'Empty/duplicate executable checksum inventory')
    return names


def commands(directory, record, spec):
    """Every expected evidence item has an actual command, scoped to the release."""
    prefix = spec['prefix']
    result = {'selftest': ('test', [], (0,)),
              'inspection': ('inspect', ['--json'], (0,)),
              'conda_inventory': ('exec', ['/bin/micromamba', '--no-rc', 'env', 'export', '-p', prefix, '--explicit'], (0,)),
              'executable_checksums': ('exec', ['/bin/sh', '-c', 'cd "$1"; shift; sha256sum "$@"', 'hash', prefix+'/bin', *checksums(directory, record)], (0,))}
    if 'python_inventory' in record['records']:
        result['python_inventory'] = ('exec', [prefix+'/bin/python', '-I', '-m', 'pip', 'freeze'], (0,))
        # Check the actual pre/post-install checksums recorded inside this build.
        result['before_install'] = ('exec', ['cat', prefix+'-aligners-before.sha256'], (0,))
        result['after_install'] = ('exec', ['cat', prefix+'-aligners.sha256'], (0,))
    for name in record['records'].get('embedded_scripts', []):
        result['script:'+name] = ('exec', ['cat', prefix+'-scripts/'+name], (0,))
    for tool, argv in spec['version_commands'].items():
        lp.require(isinstance(argv, list) and bool(argv) and all(isinstance(x, str) for x in argv) and
                   re.fullmatch(r'[A-Za-z0-9_.+-]+', argv[0]), 'Invalid version probe')
        result['version:'+tool] = ('exec', [prefix+'/bin/'+argv[0], *argv[1:]],
                                  (0, *spec.get('allowed_nonzero_version_codes', {}).get(tool, [])))
    return result


def validate_outputs(directory, record, spec, outputs):
    required = commands(directory, record, spec)
    lp.require(isinstance(outputs, dict) and set(outputs) == set(required), 'Incomplete container validation evidence')
    for name, result in outputs.items():
        lp.require(isinstance(result, dict) and set(result) == {'exit_code', 'stdout'} and
                   type(result['exit_code']) is int and result['exit_code'] in required[name][2] and
                   isinstance(result['stdout'], str) and len(result['stdout']) <= 4_000_000,
                   f'Failed or malformed container validation evidence: {name}')
    def text(name):
        return outputs[name]['stdout']
    def archived(role):
        return role_path(directory, record, role).read_text()
    expected_lock = explicit(archived('conda_lock'))
    lp.require(len(expected_lock) == record['conda_package_count'] and
               explicit(text('conda_inventory')) == expected_lock, 'Installed Conda packages differ from release lock')
    expected_hashes = sorted(archived('executable_checksums').splitlines())
    lp.require(sorted(text('executable_checksums').splitlines()) == expected_hashes,
               'Installed executable checksums differ from archived release')
    if 'python_inventory' in record['records']:
        lp.require(sorted(text('python_inventory').splitlines()) == sorted(archived('python_inventory').splitlines()),
                   'Installed Python inventory differs from release')
        for key in ('before_install', 'after_install'):
            lp.require(sorted(text(key).splitlines()) == expected_hashes,
                       'HUMAnN installation changed expected aligners')
    for name in record['records'].get('embedded_scripts', []):
        lp.require(db.digest_bytes(text('script:'+name).encode()) == record['evidence'][name],
                   f'Embedded script differs: {name}')
    for tool, version in record['software'].items():
        reported = spec.get('reported_version_overrides', {}).get(tool, version)
        lp.require(re.search(r'(?<![0-9.])'+re.escape(reported)+r'(?![0-9.])', text('version:'+tool)),
                   f'Unexpected {tool} version (expected {reported})')
    for marker in spec['test_markers']:
        lp.require(marker in text('selftest'), f'Missing functional self-test marker: {marker}')
    inspection = db.parse(text('inspection'), 'container inspect')
    labels = inspection['data']['attributes']['labels']
    lp.require(labels.get('org.opencontainers.image.base.digest') == record['base_image']['digest'],
               'Built image base digest differs from release')


def manifest(record, record_sha, image_sha, outputs):
    return {'schema_version': 1, 'kind': record['kind'], 'version': record['version'],
            'release_sha256': record_sha, 'image_sha256': image_sha,
            'build_input_sha256': record['evidence'],
            'source_sha256': record.get('source', {}).get('sha256'),
            'outputs': outputs}


def approval(directory, record, record_sha, image, digest):
    """Do not infer approval from an image checksum or a pass flag alone."""
    path = manifest_path(image)
    if not db.present(path):
        return None
    # Reject writable-by-others evidence and require same installation owner.
    a, b = db.regular(path), db.regular(image)
    lp.require(a.st_uid == b.st_uid and not (a.st_mode & 0o022 or b.st_mode & 0o022),
               'Managed image and installation evidence must share an owner and not be writable by others')
    data, sha = db.read_json(path)
    expected = manifest(record, record_sha, digest, data.get('outputs'))
    lp.require(data == expected, 'Managed installation evidence does not match image/release identity')
    validate_outputs(directory, record, plan(directory, record), data['outputs'])
    return {'method': 'managed-build', 'evidence_sha256': sha}
