#!/usr/bin/env python3
"""Project-mode container release catalog and image approval.

The committed release is authoritative for approved historical image bytes
and the requirements for controlled managed installations. Legacy .sha256
sidecars are not read here. Managed evidence is checked by the shared
installation validator; compute controllers independently rerun the probes.
Neither this module nor status builds or writes files.
"""
from pathlib import Path
import os
import re

import database_manager as db
import launcher_preflight as lp
import container_installation as ci

KINDS = {'PROFILE': 'profiling', 'PREPROCESS': 'preprocessing'}
VERSION = re.compile(r'v[1-9][0-9]*')
REQUIRED_ROLES = {'definition', 'conda_lock', 'reported_versions',
                  'image_inspection', 'executable_checksums'}
# Evidence roles, not names or release-specific versions, are the contract.
# A diagnostic directory or historical diagnostic record is never required.
FAMILY_ROLES = {'profiling': {'python_inventory'},
                'preprocessing': {'embedded_scripts'}}


def release(alpine, prefix, version):
    """Load a committed release by name; there is no second version allowlist."""
    lp.require(prefix in KINDS and isinstance(version, str) and VERSION.fullmatch(version),
               f'Invalid {prefix}_VERSION: {version!r}')
    kind = KINDS[prefix]
    catalog = Path(alpine) / 'containers' / kind
    directory = catalog / version
    lp.require(directory.is_dir() and (directory/'release.json').is_file(),
               f'Unsupported {prefix}_VERSION={version}: no committed release specification')
    for path in (catalog.parent, catalog, directory):
        db.directory(path)
    record, record_sha = db.read_json(directory / 'release.json')
    lp.require(record.get('schema_version') == 1 and record.get('kind') == kind and
               record.get('version') == version and
               db.HEX.fullmatch(record.get('validated_image_sha256', '')) is not None,
               f'Invalid release record: {directory}')
    compatible = record.get('compatible_reference_versions')
    lp.require(isinstance(compatible, list) and bool(compatible) and
               all(isinstance(v, str) and VERSION.fullmatch(v) for v in compatible) and
               len(set(compatible)) == len(compatible),
               f'Invalid reference compatibility list: {directory}')
    software = record.get('software')
    lp.require(isinstance(software, dict) and bool(software) and
               all(isinstance(k, str) and isinstance(v, str) and k and v for k,v in software.items()),
               f'Invalid software version specification: {directory}')
    files = record.get('evidence', {})
    lp.require(isinstance(files, dict) and bool(files),
               f'Invalid release evidence inventory: {directory}')
    roles = record.get('records', {})
    lp.require(isinstance(roles, dict) and (REQUIRED_ROLES | FAMILY_ROLES[kind]) <= set(roles),
               f'Incomplete release evidence roles: {directory}')
    declared = []
    for role, names in roles.items():
        # Only the explicit collection role may name multiple input files.
        if role == 'embedded_scripts':
            lp.require(isinstance(names, list) and bool(names), 'Missing embedded script inputs')
        else:
            lp.require(isinstance(names, str), f'Invalid evidence role: {role}')
            names = [names]
        lp.require(all(isinstance(name, str) and name in files for name in names),
                   f'Unhashed release evidence role: {role}')
        declared.extend(names)
    lp.require(set(declared) == set(files) and len(declared) == len(set(declared)),
               f'Incomplete or ambiguous release evidence inventory: {directory}')
    for name, digest in files.items():
        lp.require(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name) and
                   name != 'release.json' and isinstance(digest, str) and db.HEX.fullmatch(digest),
                   f'Invalid release evidence entry: {name!r}')
        lp.require(db.hash_file(directory / name) == digest,
                   f'Container release evidence changed: {directory / name}')
    return record, record_sha


def selected(alpine, values, prefix):
    record, record_sha = release(alpine, prefix, values[prefix + '_VERSION'])
    if 'DB_VERSION' in values:
        lp.require(values['DB_VERSION'] in record['compatible_reference_versions'],
                   f'{prefix} release is not validated with selected DB_VERSION={values["DB_VERSION"]}')
    return record, record_sha


def approval(directory, record, record_sha, image, digest):
    """One policy for the archived original and controlled managed installations."""
    if digest == record['validated_image_sha256']:
        return {'method': 'archived-original', 'evidence_sha256': record_sha}
    return ci.approval(directory, record, record_sha, image, digest)


def release_directory(alpine, record):
    return Path(alpine)/'containers'/record['kind']/record['version']


def image_digest(image):
    """Measure actual bytes. Never use a local sidecar as an identity source."""
    image = Path(image)
    lp.require(image.is_file() and image.stat().st_size > 0, f'Missing/empty SIF: {image}')
    return db.hash_file(image)


def _identity(alpine, values, prefix, image, digest):
    record, record_sha = selected(alpine, values, prefix)
    evidence = approval(release_directory(alpine, record), record, record_sha, image, digest)
    lp.require(evidence is not None,
               f'{prefix}_SIF SHA256 mismatch with approved {record["version"]} image; '
               'do not approve an image by changing local checksums or release records.')
    key = prefix.lower()
    return {key+'_sif': str(image), key+'_sif_sha256': digest,
            key+'_release_sha256': record_sha, key+'_approval': evidence}


def verify(alpine, values, prefix, image):
    """Single project-mode verifier used by check, submission and queued preflight."""
    return _identity(alpine, values, prefix, image, image_digest(image))


def verify_capture(alpine, values, prefix, captured):
    """Recheck the captured approval after preflight; do not hash a SIF twice.

    Called only inside submission after verify() measured the bytes. The queued
    controller remeasures the actual image independently before execution.
    """
    key = prefix.lower()
    image = Path(values[prefix+'_SIF'])
    identity = _identity(alpine, values, prefix, image, captured[key+'_sif_sha256'])
    lp.require(all(captured.get(k) == v for k,v in identity.items()),
               f'{prefix} release or approval changed during submission')


def same_capture(previous, current, prefix):
    key = prefix.lower()
    return all(k in previous and k in current and previous[k] == current[k]
               for k in (key+'_sif', key+'_sif_sha256', key+'_release_sha256', key+'_approval'))


def status(alpine, values, images, prefixes=None):
    """Report missing, approved or unrecognized SIFs without writing anything."""
    rows = []
    for prefix, image in zip(prefixes or KINDS, images):
        record, record_sha = selected(alpine, values, prefix)
        row = {'kind': KINDS[prefix], 'release': record['version'], 'path': str(image),
               'release_record_sha256': record_sha,
               'expected_image_sha256': record['validated_image_sha256'],
               'software': record['software'],
               'compatible_reference_versions': record['compatible_reference_versions']}
        if not os.path.lexists(image):
            row['state'] = 'incomplete_installation' if db.present(ci.manifest_path(image)) else 'missing'
        else:
            try:
                digest = image_digest(image)
                row['image_sha256'] = digest
                evidence = approval(release_directory(alpine, record), record, record_sha, image, digest)
                row['state'] = 'ready' if evidence is not None else 'unrecognized_image'
                if evidence is not None:
                    row['approval'] = evidence
            except (lp.PreflightError, db.DatabaseError, OSError, ValueError, KeyError, TypeError) as exc:
                row['state'] = 'invalid_installation'
                row['error'] = str(exc)
        rows.append(row)
    return rows
