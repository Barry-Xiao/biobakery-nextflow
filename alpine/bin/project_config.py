#!/usr/bin/env python3
"""010A-1b: read-only project configuration and operation-specific validation.

Never source shell files, consult alpine/site.env or inherit site settings from
os.environ. The project runtime adapter consumes the captured configuration.
A loaded configuration is not a certificate that Slurm, containers or databases work.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from types import MappingProxyType
from typing import Mapping, Optional

import analysis_resources as resources
import analysis_run as ar
import database_manager as db
import container_release as cr
import launcher_preflight as lp
import preprocess_reads
import project_init as pi

KEYS = frozenset({
    'READS_ROOT', 'READ_TYPE', 'DB_ROOT', 'DB_VERSION', 'DB_POLICY',
    'PROFILE_VERSION', 'PROFILE_SIF', 'PREPROCESS_VERSION', 'PREPROCESS_SIF',
    'SLURM_ACCOUNT', 'SLURM_PARTITION', 'SLURM_QOS', 'SLURM_LONG_QOS',
    'CONTROLLER_TIME', 'CONTROLLER_CPUS', 'CONTROLLER_MEM',
    'NEXTFLOW_MODULE', 'NXF_VER', 'NEXTFLOW_BIN',
})
OPERATIONS = ('samples', 'pilot', 'db-status', 'db-prepare',
              'container-status', 'container-prepare', 'analysis')
# DB v1 remains an execution-engine constraint (reference workflows are v1-only).
# Container versions are discovered from their committed release catalog.
PINNED = {'DB_VERSION': 'v1', 'SLURM_PARTITION': 'acpu',
          'SLURM_QOS': 'cpu-normal', 'SLURM_LONG_QOS': 'cpu-long',
          'NEXTFLOW_MODULE': 'nextflow/25.10.2', 'NXF_VER': '25.10.2'}


class ConfigError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise ConfigError(message)


def safe_path(value, label):
    try:
        return lp.safe_path(value, label)
    except lp.PreflightError as exc:
        raise ConfigError(str(exc)) from exc


def separate(a, b, label):
    require(not ar.overlap(a, b), f'{label} overlaps protected path: {a} / {b}')


def directory(path, writable=False):
    require(path.is_dir() and not path.is_symlink() and
            os.access(path, os.R_OK | os.X_OK | (os.W_OK if writable else 0)),
            f'Expected accessible non-symlink project directory: {path}')


def config_bytes(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1,
            f'Expected independent regular configuration file: {path}')
    return path.read_bytes()


def parse_site(content):
    """Plain literal assignments only; comments, blank lines and CRLF allowed."""
    settings = {}
    for number, line in enumerate(content.decode('utf-8').splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        line = re.split(r'\s+#', line, maxsplit=1)[0].rstrip()
        match = re.fullmatch(r'([A-Z][A-Z0-9_]*)=([A-Za-z0-9_./:-]+)', line)
        require(match is not None, f'site.env line {number}: expected literal KEY=value (no shell syntax)')
        key, value = match.groups()
        require(key in KEYS, f'site.env line {number}: unknown or legacy setting {key}')
        require(key not in settings, f'site.env line {number}: duplicate setting {key}')
        settings[key] = value
    return settings


def setting(values, key):
    value = values.get(key, '')
    require(bool(value) and 'CHANGE_ME' not in value, f'Configure {key} in project config/site.env')
    return value


def choice(values, key, allowed):
    value = setting(values, key)
    require(value in allowed, f'{key}: supported values: {", ".join(allowed)}')
    return value


def pinned(values, key):
    return choice(values, key, (PINNED[key],))


def build_scheduler(values):
    """A container build needs normal Slurm resources, not Nextflow settings."""
    account = setting(values, 'SLURM_ACCOUNT')
    require(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', account), 'Invalid SLURM_ACCOUNT')
    for key in ('SLURM_PARTITION', 'SLURM_QOS'):
        pinned(values, key)


def scheduler(values):
    build_scheduler(values)
    for key in ('SLURM_LONG_QOS', 'NEXTFLOW_MODULE', 'NXF_VER'):
        pinned(values, key)
    binary = setting(values, 'NEXTFLOW_BIN')
    if '/' in binary:
        safe_path(binary, 'NEXTFLOW_BIN')
    else:
        require(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', binary), 'Invalid NEXTFLOW_BIN')
    cpus = setting(values, 'CONTROLLER_CPUS')
    require(re.fullmatch(r'[1-9][0-9]*', cpus),
            'CONTROLLER_CPUS must be a positive integer')
    mem = setting(values, 'CONTROLLER_MEM')
    require(re.fullmatch(r'[1-9][0-9]*G', mem) and int(mem[:-1]) <= 250,
            'CONTROLLER_MEM must be positive GiB <=250G')
    match = re.fullmatch(r'([1-7])-([0-2][0-9]):([0-5][0-9]):([0-5][0-9])',
                         setting(values, 'CONTROLLER_TIME'))
    require(match is not None, 'CONTROLLER_TIME must use D-HH:MM:SS for cpu-long')
    d, h, m, s = map(int, match.groups())
    seconds = d * 86400 + h * 3600 + m * 60 + s
    require(h < 24 and 86400 < seconds <= 7 * 86400,
            'Controller cpu-long requires >24h and <=7d')
    return seconds


def project_directories(root):
    return (root, root / 'config', root / 'samplesheets', root / 'runs')


def read_root(values, root, repo):
    raw = safe_path(setting(values, 'READS_ROOT'), 'READS_ROOT')
    require(raw.is_dir() and os.access(raw, os.R_OK | os.X_OK), f'Inaccessible READS_ROOT: {raw}')
    for protected in (*project_directories(root), repo):
        separate(raw, protected, 'READS_ROOT')
    return raw


def database_root(values, root, repo, raw=None):
    path = safe_path(setting(values, 'DB_ROOT'), 'DB_ROOT')
    version = pinned(values, 'DB_VERSION')
    choice(values, 'DB_POLICY', ('auto', 'reuse-only'))
    require(path.name != version and path.resolve().name != version,
            'DB_ROOT must be the parent of the versioned release, not v1 itself')
    for protected in (*project_directories(root), repo, raw):
        if protected is not None:
            separate(path, protected, 'DB_ROOT')
    # Missing paths are legitimate. Never create a database root here.
    lp.writable_parent(path, 'DB_ROOT', writable=False)
    return path


def image_paths(values, root, repo, raw=None, reference=None, profiling_only=False, prefixes=None):
    images = []
    for prefix in (prefixes or (('PROFILE',) if profiling_only else ('PROFILE', 'PREPROCESS'))):
        setting(values, prefix + '_VERSION')
        try:
            cr.selected(repo/'alpine', values, prefix)
        except lp.PreflightError as exc:
            raise ConfigError(str(exc)) from exc
        path = safe_path(setting(values, prefix + '_SIF'), prefix + '_SIF')
        require(path.suffix == '.sif', f'{prefix}_SIF must name a .sif file')
        for protected in (*project_directories(root), repo, raw, reference, *images):
            if protected is not None:
                separate(path, protected, prefix + '_SIF')
        if os.path.lexists(path):
            require(path.is_file(), f'Not a regular container file: {path}')
        images.append(path)
    return tuple(images)


def unique_json(content):
    return json.loads(content, object_pairs_hook=resources.unique_object)


@dataclass(frozen=True)
class ProjectConfig:
    root: Path
    alpine: Path
    operation: str
    settings: Mapping[str, str]
    site_bytes: bytes
    raw_root: Optional[Path]
    db_root: Optional[Path]
    images: tuple
    image_prefixes: tuple
    # Captured once; the runtime snapshots these bytes, not mutable live files.
    analysis_files: Mapping[str, bytes]

    @property
    def run_root(self):
        return self.root / 'runs'

    @property
    def samplesheets(self):
        return self.root / 'samplesheets'

    def reference_status(self, full=False):
        require(self.db_root is not None, 'Operation has no validated database configuration')
        return self._manager().status(full=full)

    def _manager(self):
        return db.Manager(self.db_root, self.settings['DB_VERSION'],
                          lock_dir=self.alpine / 'conf/references')

    def reference_plan(self):
        require(self.operation in ('analysis', 'db-prepare'), 'Operation cannot plan database preparation')
        plan = lp.reference_plan(self._manager())
        require(self.settings['DB_POLICY'] != 'reuse-only' or plan['action'] == 'reuse',
                'DB_POLICY=reuse-only requires a ready compatible database; no preparation allowed')
        lp.writable_parent(self.db_root, 'DB_ROOT', writable=plan['action'] != 'reuse')
        return plan

    def verify_images(self):
        """Measure installed images against the selected release specifications."""
        require(bool(self.images), 'Operation has no validated container configuration')
        result = {}
        for prefix, image in zip(self.image_prefixes, self.images):
            identity = cr.verify(self.alpine, self.settings, prefix, image)
            result[str(image)] = identity[prefix.lower()+'_sif_sha256']
        return result


def project_structure(project, alpine=pi.ALPINE, *, write_samples=False, write_runs=False):
    """Validate project ownership without reading mutable user configuration."""
    root = pi.project_path(project)
    alpine = safe_path(str(alpine), 'Repository alpine directory')
    repo = alpine.parent
    separate(root, repo, 'Project')
    directory(root)
    marker = unique_json(config_bytes(root / 'project.json'))
    require(type(marker) is dict and set(marker) == {'schema_version'} and
            type(marker['schema_version']) is int and marker['schema_version'] == 1,
            'Unsupported or incomplete project marker')
    directory(root / 'config')
    directory(root / 'samplesheets', writable=write_samples)
    directory(root / 'runs', writable=write_runs)
    # Detect aliases of repository or sibling project directories, not only
    # lexical path overlap. Do not canonicalize the effective tool paths.
    children = project_directories(root)[1:]
    for i, child in enumerate(children):
        separate(child, repo, 'Project directory')
        for sibling in children[:i]:
            separate(child, sibling, 'Project directory')
    return root, alpine


def load_project(project, operation, alpine=pi.ALPINE, *, prefixes=None):
    """Load explicit project. No writes, external commands or legacy fallback.

    Only relevant settings are required for each operation. Syntax and known
    keys are always checked. Database/installation status is a separate read-only
    call; no preparation authorization survives a future state change.
    """
    require(operation in OPERATIONS, f'Unsupported project operation: {operation}')
    require(prefixes is None or (operation in ('container-status', 'container-prepare') and
            prefixes and len(set(prefixes)) == len(prefixes) and set(prefixes) <= set(cr.KINDS)),
            'Invalid container selection')
    root, alpine = project_structure(project, alpine,
        write_samples=operation in ('samples', 'pilot'),
        write_runs=operation in ('analysis', 'db-prepare', 'container-prepare'))
    repo = alpine.parent
    site = config_bytes(root / 'config/site.env')
    values = parse_site(site)
    raw = reference = None
    images = ()
    files = {}
    if operation in ('samples', 'pilot', 'analysis', 'db-prepare', 'container-prepare'):
        raw = read_root(values, root, repo)
    if operation == 'samples':
        choice(values, 'READ_TYPE', ('paired', 'single'))
    if operation in ('db-status', 'db-prepare', 'analysis', 'container-prepare'):
        reference = database_root(values, root, repo, raw)
    if operation in ('analysis', 'db-prepare'):
        seconds = scheduler(values)
    elif operation == 'container-prepare':
        build_scheduler(values)
    if operation in ('analysis', 'db-prepare', 'container-status', 'container-prepare'):
        images = image_paths(values, root, repo, raw, reference, profiling_only=operation == 'db-prepare', prefixes=prefixes)
    if operation == 'analysis':
        for path in images:
            require(path.is_file(),
                    f'Missing container: {path}; prepare containers first')
        for name in ('resources.json', 'preprocessing.json', 'profiling.yaml'):
            files[name] = config_bytes(root / 'config' / name)
        data = resources.validate(unique_json(files['resources.json']))
        require(all(r['time_minutes'] * 60 < seconds for phase in resources.PHASES
                    for r in data[phase]['processes'].values()),
                'Individual task time must be shorter than controller allocation')
        # JSON semantic equality with strict types (True != 1 here). No new
        # science options, arbitrary YAML or extra CLI flags are enabled.
        require(json.dumps(unique_json(files['preprocessing.json']), sort_keys=True) ==
                json.dumps(preprocess_reads.PILOT_PROFILE, sort_keys=True),
                'Unsupported preprocessing settings; retain the validated profile')
        require(files['profiling.yaml'] == (alpine / 'conf/functional-pilot.yaml').read_bytes(),
                'Unsupported profiling settings; retain the exact validated profile')
    return ProjectConfig(root, alpine, operation, MappingProxyType(values), site,
                         raw, reference, images, tuple(prefixes or (('PROFILE',) if operation == 'db-prepare' else cr.KINDS)) if images else (), MappingProxyType(files))
