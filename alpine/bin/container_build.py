#!/usr/bin/env python3
"""Managed, independently scheduled container construction from release records.

No legacy site.env, diagnostic directory, package solve, or existing SIF rewrite.
Build evidence is retained in the infrastructure run; the destination manifest
binds the successful checks to the installed image. Failed runs are preserved.
"""
import argparse
import fcntl
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from urllib.parse import urlsplit

import analysis_run as ar
import container_installation as ci
import container_release as cr
import database_manager as db
import launcher_preflight as lp
import project_config as pc
import project_init as pi


def put(path, data):
    with path.open('xb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def inspect(values, root, alpine, prefix):
    raw = pc.read_root(values, root, alpine.parent)
    reference = pc.database_root(values, root, alpine.parent, raw)
    pc.build_scheduler(values)
    image, = pc.image_paths(values, root, alpine.parent, raw, reference, prefixes=(prefix,))
    # Selecting one kind never requires the other kind's release or installation.
    # If the other destination is configured, still prevent collisions.
    other_prefix = next(k for k in cr.KINDS if k != prefix)
    other_value = values.get(other_prefix+'_SIF', '')
    protected = [root, alpine.parent, raw, reference]
    if other_value and 'CHANGE_ME' not in other_value:
        other = pc.safe_path(other_value, other_prefix+'_SIF')
        protected.extend([other, ci.manifest_path(other), ci.lock_path(other)])
    for dest in (image, ci.manifest_path(image), ci.lock_path(image)):
        for path in protected:
            pc.separate(dest, path, 'Container installation')
    record, sha = cr.selected(alpine, values, prefix)
    directory = cr.release_directory(alpine, record)
    row, = cr.status(alpine, values, (image,), (prefix,))
    pc.require(row['state'] in ('ready', 'missing'),
               f'{prefix} has an unapproved or incomplete installation; never overwrite: {image}; {row.get("error", row["state"])}')
    if row['state'] == 'missing':
        lp.writable_parent(image.parent, 'Container destination')
        spec = ci.plan(directory, record)
    else:
        spec = None
    return image, record, sha, directory, spec, row['state']


def settings_text(values, spec):
    res = spec['resources']
    settings = {k: values[k] for k in ('SLURM_ACCOUNT','SLURM_PARTITION','SLURM_QOS')}
    settings.update(BUILD_CPUS=str(res['cpus']), BUILD_MEM=str(res['memory_gib'])+'G',
                    BUILD_TIME=str(res['time_minutes']))
    return ''.join(f'export {k}={shlex.quote(v)}\n' for k,v in settings.items())


def create(project, prefixes, alpine=pi.ALPINE):
    cfg = pc.load_project(project, 'container-prepare', alpine, prefixes=prefixes)
    # Validate all selected destinations before writing any snapshots or submitting jobs.
    targets = [(prefix, inspect(cfg.settings, cfg.root, cfg.alpine, prefix)) for prefix in prefixes]
    missing = [(prefix, t) for prefix,t in targets if t[-1] == 'missing']
    if not missing:
        return []
    revision = ar.git_commit(cfg.alpine.parent)
    parent = cfg.run_root/'infrastructure'
    parent.mkdir(exist_ok=True)
    pc.directory(parent, writable=True)
    runs = []
    for prefix, (image, record, sha, directory, spec, state) in missing:
        run = Path(tempfile.mkdtemp(prefix='container-'+record['kind']+'-', dir=parent))
        put(run/'project-site.env', cfg.site_bytes)
        put(run/'settings.env', settings_text(cfg.settings, spec).encode())
        snapshot = {'schema_version': 1, 'kind': 'container_prepare', 'prefix': prefix,
                    'project': str(cfg.root), 'run': str(run), 'revision': revision,
                    'image': str(image), 'release_sha256': sha,
                    'files': {name: db.hash_file(run/name) for name in ('project-site.env','settings.env')}}
        put(run/'snapshot.json', db.canonical(snapshot))
        runs.append(run)
    return runs


def verify(run, alpine=pi.ALPINE):
    run = pc.safe_path(str(run), 'Infrastructure run')
    db.directory(run)
    snapshot = db.read_json(run/'snapshot.json')[0]
    prefix = snapshot.get('prefix')
    pc.require(snapshot.get('schema_version') == 1 and snapshot.get('kind') == 'container_prepare'
               and prefix in cr.KINDS and snapshot.get('run') == str(run), 'Invalid container preparation snapshot')
    root, alpine = pc.project_structure(snapshot['project'], alpine, write_runs=True)
    pc.require(run.parent == root/'runs/infrastructure' and run.name.startswith('container-'+cr.KINDS[prefix]+'-'),
               'Not a managed container preparation run')
    db.directory(run.parent)
    pc.require(ar.git_commit(alpine.parent) == snapshot['revision'], 'Workflow revision changed while queued')
    pc.require(set(snapshot['files']) == {'project-site.env','settings.env'}, 'Invalid build snapshot inventory')
    for name, digest in snapshot['files'].items():
        pc.require(db.hash_file(run/name) == digest, f'Changed snapshot file: {name}')
    values = pc.parse_site((run/'project-site.env').read_bytes())
    image, record, sha, directory, spec, state = inspect(values, root, alpine, prefix)
    pc.require(str(image) == snapshot['image'] and sha == snapshot['release_sha256'],
               'Container destination or release changed while queued')
    spec = ci.plan(directory, record)
    pc.require((run/'settings.env').read_text() == settings_text(values, spec), 'Inconsistent saved build settings')
    return image, record, sha, directory, spec, state


def source_download(source, dest):
    url = urlsplit(source['url'])
    lp.require(url.scheme == 'https' and url.hostname == 'files.pythonhosted.org' and
               not url.username and not url.password and source['filename'] == dest.name and
               type(source['size_bytes']) is int and source['size_bytes'] > 0 and
               db.HEX.fullmatch(source['sha256']), 'Invalid locked source specification')
    count = 0
    with urllib.request.urlopen(source['url'], timeout=60) as response, dest.open('xb') as out:
        final = urlsplit(response.geturl())
        lp.require(final.scheme == 'https' and final.hostname == url.hostname, 'Unexpected source redirect')
        while True:
            chunk = response.read(1024*1024)
            if not chunk:
                break
            count += len(chunk)
            lp.require(count <= source['size_bytes'], 'Source exceeds locked size')
            out.write(chunk)
    lp.require(count == source['size_bytes'] and db.hash_file(dest) == source['sha256'], 'Source size/checksum mismatch')


def stage_inputs(directory, record, work):
    # Managed definitions use the fixed filenames supplied here, not historical
    # diagnostic artifacts or the mutable live workflow scripts.
    inputs = {'managed.def': ci.role_path(directory, record, 'build_definition'),
              'conda-explicit.txt': ci.role_path(directory, record, 'conda_lock')}
    inputs.update({name: directory/name for name in record['records'].get('embedded_scripts', [])})
    for name, src in inputs.items():
        put(work/name, src.read_bytes())
        lp.require(db.hash_file(work/name) == record['evidence'][src.name], f'Changed build input: {name}')
    if 'source' in record:
        name = record['source']['filename']
        lp.require(Path(name).name == name and name not in inputs and name not in ('.','..'), 'Invalid source filename')
        source_download(record['source'], work/name)


def local_scratch(run, alpine, spec):
    """Fakeroot needs a verified local filesystem, not an inferred scratch path.

    CURC documents SLURM_SCRATCH; SLURM_TMPDIR and /tmp are alternatives only
    after checking the effective filesystem, path isolation and free bytes.
    """
    values = pc.parse_site((run/'project-site.env').read_bytes())
    project = Path(db.read_json(run/'snapshot.json')[0]['project'])
    protected = [project, alpine.parent, Path(values['READS_ROOT']), Path(values['DB_ROOT'])]
    for prefix in cr.KINDS:
        value = values.get(prefix+'_SIF','')
        if value and 'CHANGE_ME' not in value:
            image = pc.safe_path(value,prefix+'_SIF')
            protected.extend([image, ci.manifest_path(image), ci.lock_path(image)])
    failures = []
    for name, value in [('SLURM_SCRATCH',os.environ.get('SLURM_SCRATCH')),
                        ('SLURM_TMPDIR',os.environ.get('SLURM_TMPDIR')),('/tmp','/tmp')]:
        if not value:
            continue
        try:
            base = pc.safe_path(value,'Local build scratch')
            pc.directory(base,writable=True)
            for path in protected:
                pc.separate(base,path,'Local build scratch')
            fstype = subprocess.check_output(['findmnt','-n','-o','FSTYPE','-T',str(base)],text=True).strip()
            lp.require(fstype in ('ext4','xfs','btrfs'),f'Unsupported local build filesystem: {fstype}')
            free = shutil.disk_usage(base).free
            lp.require(free >= spec['min_build_free_gib']*1024**3,
                       f'Less than {spec["min_build_free_gib"]} GiB free on local build scratch')
        except (lp.PreflightError,pc.ConfigError,OSError,subprocess.CalledProcessError) as exc:
            failures.append(f'{name}: {exc}')
            continue
        local = Path(tempfile.mkdtemp(prefix='bb-container-',dir=base))
        st = local.stat()
        put(run/'local-build-storage.json',db.canonical({'source':name,'base':str(base),
            'filesystem':fstype,'free_bytes_before_build':free,'temporary_directory':str(local)}))
        return local,(st.st_dev,st.st_ino),protected
    raise lp.PreflightError('No verified local build scratch; inspect SLURM_SCRATCH, filesystem and space. '+ '; '.join(failures))


def cleanup_local(local, identity, protected):
    """Remove only the exact private local build directory we created."""
    try:
        from run_retention import mount_points
        db.directory(local)
        st = local.stat()
        lp.require((st.st_dev,st.st_ino)==identity and st.st_uid==os.getuid(), 'Local build directory changed')
        for path in protected:
            pc.separate(local,path,'Local build cleanup')
        resolved = local.resolve()
        lp.require(not any(p==resolved or resolved in p.parents for p in mount_points()),'Mount inside local build scratch')
        lp.require(shutil.rmtree.avoids_symlink_attacks, 'No safe recursive removal available')
        shutil.rmtree(local)
    except (lp.PreflightError,pc.ConfigError,db.DatabaseError,OSError,ValueError) as exc:
        print(f'WARNING: retained local build scratch {local}: {exc}',file=sys.stderr)


def build_env(work, local=None):
    # Do not inherit host container bind/overlay/env controls or Python/Conda
    # configuration. All writable tool locations are newly owned paths.
    env = {k:v for k,v in os.environ.items() if not k.startswith(('APPTAINER','SINGULARITY','MAMBA_','CONDA_','PYTHON'))
           and k not in ('BASH_ENV','ENV','LD_PRELOAD')}
    for key,name in [('APPTAINER_TMPDIR','tmp'), ('APPTAINER_CACHEDIR','cache'), ('HOME','home'),
                     ('XDG_CACHE_HOME','xdg-cache'), ('XDG_CONFIG_HOME','xdg-config')]:
        path = (local or work)/name
        path.mkdir(mode=0o700)
        env[key] = str(path)
    env.update(TMPDIR=env['APPTAINER_TMPDIR'], TEMP=env['APPTAINER_TMPDIR'], TMP=env['APPTAINER_TMPDIR'],
               PWD=str(work), PYTHONNOUSERSITE='1')
    return env


def build_candidate(work, env):
    image = work/'candidate.sif'
    with (work/'build.log').open('xb') as log:
        subprocess.run(['apptainer','build','--fakeroot',str(image),'managed.def'],
                       cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    cr.image_digest(image)
    return image


def collect_outputs(directory, record, spec, image, work, env):
    outputs = {}
    isolation = ['--cleanenv','--contain','--no-mount','home,cwd,hostfs,bind-paths','--pwd','/']
    for index,(name,(action,args,allowed)) in enumerate(ci.commands(directory, record, spec).items()):
        cmd = ['apptainer',action]
        cmd += [*args,str(image)] if action == 'inspect' else [*isolation,str(image),*args]
        stdout, stderr = work/f'probe-{index:02d}.out', work/f'probe-{index:02d}.err'
        with stdout.open('xb') as out, stderr.open('xb') as err:
            result = subprocess.run(cmd, cwd=work, env=env, stdout=out, stderr=err)
        lp.require(result.returncode in allowed, f'Container validation failed: {name}; see {stdout} and {stderr}')
        lp.require(stdout.stat().st_size <= 4_000_000 and stderr.stat().st_size <= 4_000_000, 'Unexpectedly large validation output')
        text = stdout.read_bytes().decode('utf-8')
        if name.startswith('version:') or name == 'selftest':
            text += stderr.read_bytes().decode('utf-8')
        outputs[name] = {'exit_code':result.returncode,'stdout':text}
    ci.validate_outputs(directory, record, spec, outputs)
    return outputs


def install(image, candidate, record, sha, outputs, validated_digest):
    """Exclusive publication, no replace. Manifest is written before the image.

    If interrupted between publications, the orphan manifest blocks automatic
    retry. Never delete unknown installations or recover by overwriting.
    """
    receipt = ci.manifest_path(image)
    lp.require(not db.present(image) and not db.present(receipt), 'Container destination appeared; refuse overwrite')
    digest = cr.image_digest(candidate)
    lp.require(digest == validated_digest, 'Candidate SIF changed after validation')
    fd, staged = tempfile.mkstemp(prefix='.container-image-', dir=image.parent)
    staged = Path(staged)
    with os.fdopen(fd,'wb') as out, candidate.open('rb') as inp:
        shutil.copyfileobj(inp,out,4*1024*1024)
        out.flush(); os.fsync(out.fileno())
    lp.require(db.hash_file(staged) == digest, 'Staged image checksum differs')
    fd, temporary = tempfile.mkstemp(prefix='.container-manifest-', dir=image.parent)
    temporary = Path(temporary)
    with os.fdopen(fd,'wb') as out:
        out.write(db.canonical(ci.manifest(record,sha,digest,outputs)))
        out.flush(); os.fsync(out.fileno())
    os.link(temporary,receipt); temporary.unlink(); db.sync_dir(image.parent)
    os.link(staged,image); staged.unlink(); db.sync_dir(image.parent)


def execute(run, alpine=pi.ALPINE):
    image, record, sha, directory, spec, state = verify(run, alpine)
    if state == 'ready':
        print('CONTAINER_REUSE (already approved)'); return
    image.parent.mkdir(parents=True,exist_ok=True)
    verify(run, alpine)
    lock = ci.lock_path(image)
    if db.present(lock):
        db.regular(lock)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd,'r+b') as lockfile:
        st = db.regular(lock)
        lp.require(st.st_ino == os.fstat(fd).st_ino and st.st_dev == os.fstat(fd).st_dev and st.st_uid == os.getuid(),
                   'Unsafe container preparation lock')
        try:
            fcntl.flock(fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise db.BusyError('Container preparation already active; inspect the earlier job') from exc
        image, record, sha, directory, spec, state = verify(run, alpine)
        if state == 'ready':
            print('CONTAINER_REUSE (already approved)'); return
        work = run/'build'
        work.mkdir(mode=0o700)
        local, local_identity, protected = local_scratch(run,alpine,spec)
        try:
            stage_inputs(directory,record,work)
            env = build_env(work,local)
            candidate = build_candidate(work,env)
            validated_digest = cr.image_digest(candidate)
            outputs = collect_outputs(directory,record,spec,candidate,work,env)
            lp.require(cr.image_digest(candidate) == validated_digest, 'Candidate changed during validation')
            put(run/'validation.json',db.canonical(outputs))
        finally:
            cleanup_local(local,local_identity,protected)
        # Recheck captured paths and release before publishing; never use live config.
        current = verify(run, alpine)
        lp.require(current[-1] == 'missing', 'Container destination changed during build')
        install(image,candidate,record,sha,outputs,validated_digest)
        # Verify final bytes and full evidence under the same approval policy.
        final = verify(run, alpine)
        lp.require(final[-1] == 'ready', 'Installed container did not pass release verification')
        put(run/'installation-complete.json', db.canonical({'image':str(image),'image_sha256':db.hash_file(image),
                    'manifest_sha256':db.hash_file(ci.manifest_path(image)),'release_sha256':sha}))
        print('CONTAINER_PREPARATION_PASSED: '+str(image))


def verify_use(run, alpine, operation):
    """Independently rerun managed-image probes on the compute controller.

    A locally edited manifest alone cannot make an incompatible image usable.
    Original historical image bytes already have release-specific validation;
    they incur no extra runtime self-test. No raw or database mounts here.
    """
    if operation == 'analysis':
        import project_runtime as pr
        identity = ar.verify(run, alpine)
        lp.require('project' in identity and identity['mode'] == 'analysis', 'Expected project analysis run')
        values = pr.verify_context(run, alpine, identity)
        initial = db.read_json(run/'initial-status.json')[0]
        prefixes = tuple(cr.KINDS)
    else:
        import project_db as pdb
        pdb.verify(run, alpine)
        values = pc.parse_site((run/'project-site.env').read_bytes())
        initial = db.read_json(run/'initial-status.json')[0]
        prefixes = ('PROFILE',)
    for prefix in prefixes:
        key = prefix.lower()
        # Existing controller preflight independently checks archived image
        # bytes, including the QC image. Only managed installations need the
        # additional real checks here.
        method = initial[key+'_approval']['method']
        lp.require(method in ('archived-original','managed-build'), 'Unknown container approval method')
        if method == 'archived-original':
            continue
        image = Path(values[prefix+'_SIF'])
        identity = cr.verify(alpine, values, prefix, image)
        lp.require(cr.same_capture(initial,identity,prefix), 'Container approval changed before runtime validation')
        record, sha = cr.selected(alpine,values,prefix)
        directory = cr.release_directory(alpine,record)
        spec = ci.plan(directory,record)
        work = run/('container-validation-'+record['kind'])
        work.mkdir(mode=0o700)
        env = build_env(work)
        outputs = collect_outputs(directory,record,spec,image,work,env)
        lp.require(cr.same_capture(initial,cr.verify(alpine,values,prefix,image),prefix), 'Container changed during runtime validation')
        put(work/'validation.json',db.canonical(outputs))
        print('MANAGED_CONTAINER_RUNTIME_VALIDATION_PASSED: '+record['kind'])


def main(alpine=pi.ALPINE):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    c = sub.add_parser('create'); c.add_argument('project'); c.add_argument('prefixes', nargs='+', choices=tuple(cr.KINDS))
    for cmd in ('verify','execute'):
        c = sub.add_parser(cmd); c.add_argument('run',type=Path)
    c = sub.add_parser('verify-use'); c.add_argument('run',type=Path); c.add_argument('operation',choices=['analysis','db'])
    args = parser.parse_args()
    try:
        if args.command == 'create':
            for run in create(args.project,tuple(args.prefixes),alpine):
                print(run)
        elif args.command == 'verify':
            verify(args.run,alpine)
        elif args.command == 'execute':
            execute(args.run,alpine)
        else:
            verify_use(args.run,alpine,args.operation)
        return 0
    except db.BusyError as e:
        print(f'BUSY: {e}',file=sys.stderr); return 4
    except (db.DatabaseError,lp.PreflightError,OSError,ValueError,KeyError,RuntimeError,TypeError,subprocess.CalledProcessError) as e:
        print(f'ERROR: {e}',file=sys.stderr); return 2


if __name__ == '__main__':
    os.umask(0o077)
    sys.exit(main(Path(__file__).absolute().parents[1]))
