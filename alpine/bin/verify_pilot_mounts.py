#!/usr/bin/env python3
"""Executed inside the actual Nextflow/Apptainer task; no writes to inputs or DB."""
import json
import os
from pathlib import Path
import subprocess
import sys


def readonly(path):
    if not os.path.exists(path) or not os.statvfs(path).f_flag & os.ST_RDONLY:
        raise RuntimeError(f'Missing or not mounted read-only: {path}')
    if not os.access(path,os.R_OK):
        raise RuntimeError(f'Unreadable mount: {path}')


def main(plan_path, staged):
    plan=json.loads(Path(plan_path).read_text())
    for path in ['/db',plan['release'],*plan['components'].values(),*plan['raw_roots'],*plan['reads'],*staged]:
        readonly(path)
    def identities(paths):
        return sorted((os.stat(p).st_dev,os.stat(p).st_ino) for p in paths)
    if identities(staged)!=identities(plan['reads']):
        raise RuntimeError('Staged read identity mismatch')
    if not os.path.samefile('/db',plan['release']):
        raise RuntimeError('Wrong reference bind identity')
    if not os.path.samefile('/tmp',plan['tmp']) or not os.path.samefile('/var/tmp',plan['var_tmp']):
        raise RuntimeError('Wrong temporary bind identity')
    if not any(os.path.samefile(p,plan['run']) for p in (Path.cwd(),*Path.cwd().parents)):
        raise RuntimeError('Task working directory outside private run')
    if os.environ.get('TMPDIR')!='/tmp' or any(os.statvfs(p).f_flag & os.ST_RDONLY for p in ('/tmp','/var/tmp')):
        raise RuntimeError('Container temp directory not configured as expected')
    if os.statvfs('.').f_flag & os.ST_RDONLY:
        raise RuntimeError('Task directory is read-only')
    # Test only the private task directory for writeability.
    with open('write-probe.txt','x') as f: f.write('private work directory\n')
    subprocess.run(['/opt/bb/bin/verify-aligners'],check=True,stdout=sys.stderr)
    report={'status':'passed','readonly_paths':len(plan['raw_roots'])+len(plan['reads'])+len(staged)+2+len(plan['components']),
            'staged_reads':len(staged),'work_writable':True,'python':sys.executable}
    Path('mount-probe.json').write_text(json.dumps(report,indent=2)+'\n')
    print('PILOT_MOUNT_PROBE_PASSED')


if __name__=='__main__': main(sys.argv[1],sys.argv[2:])
