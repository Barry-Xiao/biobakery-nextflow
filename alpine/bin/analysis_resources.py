#!/usr/bin/env python3
"""Strict resource-only configuration for the common full-depth workflow.

Render phase-specific Nextflow configs; never accept arbitrary Groovy or science
parameters from the resource file. No scheduler calls or execution here.
"""
import json
from pathlib import Path
import re

from launcher_preflight import MAX_CHILD_JOBS

# Local submission throttle, not an Alpine-published rate limit.
MAX_SUBMIT_RATE_PER_MINUTE = 60

PHASES = {
    'preprocessing': ('PREPROCESS_SAMPLE', 'PREPROCESS_REPORT'),
    'analysis': ('check_reads', 'metaphlan', 'humann', 'metaphlan_merge', 'humann_join', 'version_log'),
    'functional_tables': ('FUNCTIONAL_TABLES',),
}
SAMPLE_PROCESSES = {'PREPROCESS_SAMPLE', 'check_reads', 'metaphlan', 'humann'}
CONFIGS = tuple(f'resources-{phase}.config' for phase in PHASES)
SNAPSHOTS = ('resources.json', *CONFIGS)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def keys(value, expected, label):
    require(isinstance(value, dict) and set(value) == set(expected),
            f'{label}: expected exactly {", ".join(expected)}')


def integer(value, lo, hi, label):
    require(type(value) is int and lo <= value <= hi, f'{label}: integer {lo}..{hi} required')
    return value


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f'Duplicate resource key: {key}')
        result[key] = value
    return result


def validate(data):
    keys(data, ('schema_version', *PHASES), 'resources')
    integer(data['schema_version'], 1, 1, 'schema_version')
    for phase, names in PHASES.items():
        p = data[phase]
        keys(p, ('queue_size', 'submit_rate_per_minute', 'processes'), phase)
        queue = integer(p['queue_size'], 1, MAX_CHILD_JOBS, f'{phase}.queue_size')
        integer(p['submit_rate_per_minute'], 1, MAX_SUBMIT_RATE_PER_MINUTE, f'{phase}.submit_rate_per_minute')
        keys(p['processes'], names, f'{phase}.processes')
        for name in names:
            r = p['processes'][name]
            label = f'{phase}.{name}'
            keys(r, ('cpus', 'memory_gib', 'time_minutes', 'max_forks'), label)
            integer(r['cpus'], 1, 32, f'{label}.cpus')
            integer(r['memory_gib'], 1, 250, f'{label}.memory_gib')
            integer(r['time_minutes'], 1, 7*24*60, f'{label}.time_minutes')
            integer(r['max_forks'], 1, queue if name in SAMPLE_PROCESSES else 1, f'{label}.max_forks')
    return data


def load(path):
    return validate(json.loads(Path(path).read_text(), object_pairs_hook=unique_object))


def render(data, here, phase):
    validate(data)
    require(phase in PHASES, 'Unknown resource phase')
    here = str(here)
    require(re.fullmatch(r'/[A-Za-z0-9_./-]+', here) is not None, 'Unsafe configuration path')
    p = data[phase]
    lines = ['// Generated from validated resources.json; do not edit.']
    if phase == 'analysis':
        lines.append(f"includeConfig '{Path(here).parent}/nextflow.config'")
    lines.extend([f"includeConfig '{here}/conf/alpine-common.config'", 'process {'])
    if phase == 'preprocessing':
        lines.append("    container = System.getenv('PREPROCESS_SIF')")
    for name in PHASES[phase]:
        r = p['processes'][name]
        qos = 'SLURM_LONG_QOS' if r['time_minutes'] > 1440 else 'SLURM_QOS'
        lines.extend([f"    withName: '{name}' {{", f"        cpus = {r['cpus']}",
                      f"        memory = {r['memory_gib']}.GB", f"        time = {r['time_minutes']}.min",
                      f"        maxForks = {r['max_forks']}",
                      '        clusterOptions = "--account=${System.getenv(\'SLURM_ACCOUNT\')} --qos=${System.getenv(\''+qos+'\')}"'])
        if name in ('metaphlan', 'humann'):
            lines.append("        ext.reference_check = '/opt/bb/bin/verify-aligners || exit 65'")
        if name == 'metaphlan':
            lines.append('        ext.research_profile = true')
        lines.append('    }')
    lines.extend(['}', 'executor {', f"    queueSize = {p['queue_size']}",
                  f"    submitRateLimit = '{p['submit_rate_per_minute']}/1min'", '}',
                  "trace.fields = 'task_id,hash,native_id,name,status,exit,submit,start,complete,duration,realtime,cpus,%cpu,memory,peak_rss,peak_vmem,rchar,wchar'"])
    if phase == 'analysis':
        lines = lines[:2] + ['profiles {', '    alpine_analysis {'] + ['        '+line for line in lines[2:]] + ['    }', '}']
    return '\n'.join(lines)+'\n'


def snapshot(data, run, here):
    validate(data)
    (run/'resources.json').write_text(json.dumps(data, indent=2, sort_keys=True)+'\n')
    for phase in PHASES:
        (run/f'resources-{phase}.config').write_text(render(data, here, phase))
