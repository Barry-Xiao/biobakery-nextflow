"""Managed container installation: real approval/publication, fake tool outputs.

No real container build, external requests or production paths are used.
"""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from test_project_config import BASE, layout, configured, site
from test_project_runtime import engine, create as create_analysis
from test_project_cli import invoke
import analysis_run as ar
import container_build as cb
import container_installation as ci
import container_release as cr
import database_manager as db
import launcher_preflight as lp
import project_config as pc


def release_data(alpine, prefix):
    record, sha = cr.release(alpine, prefix, 'v1')
    directory = cr.release_directory(alpine, record)
    return directory, record, sha, ci.plan(directory, record)


def evidence(directory, record, spec):
    def archive(role):
        return ci.role_path(directory, record, role).read_text()
    result = {'selftest': '\n'.join(spec['test_markers']),
              'inspection': archive('image_inspection'),
              'conda_inventory': archive('conda_lock'),
              'executable_checksums': archive('executable_checksums')}
    if 'python_inventory' in record['records']:
        result.update(python_inventory=archive('python_inventory'),
                      before_install=archive('pre_install_executable_checksums'),
                      after_install=archive('executable_checksums'))
    for name in record['records'].get('embedded_scripts', []):
        result['script:'+name] = (directory/name).read_text()
    for name, version in record['software'].items():
        result['version:'+name] = name+' '+spec.get('reported_version_overrides', {}).get(name,version)+'\n'
    return {name: {'exit_code':0,'stdout':text} for name,text in result.items()}


def simulate_tools(monkeypatch, directory, record, spec, *, corrupt=None, fail_build=False):
    outputs = evidence(directory,record,spec)
    if corrupt:
        outputs[corrupt]['stdout'] = 'invalid output'
    commands = list(ci.commands(directory,record,spec).items())
    calls = []
    real_run = subprocess.run
    def run(args, **kwargs):
        if args[0] != 'apptainer':
            return real_run(args, **kwargs)
        calls.append(args)
        assert '@' not in kwargs['env']['APPTAINER_TMPDIR']
        assert Path(kwargs['env']['HOME']).is_dir()
        assert Path(kwargs['env']['APPTAINER_TMPDIR']).parent==Path(kwargs['env']['HOME']).parent
        assert 'APPTAINER_BINDPATH' not in kwargs['env']
        if args[1]=='build':
            assert args[2]=='--fakeroot' and '--notest' not in args
            assert args[-1]=='managed.def'
            assert (kwargs['cwd']/'conda-explicit.txt').read_text()==(directory/'conda-explicit.txt').read_text()
            if fail_build:
                raise subprocess.CalledProcessError(9,args)
            Path(args[-2]).write_bytes(b'new synthetic '+record['kind'].encode())
            return SimpleNamespace(returncode=0)
        name,(action,expected,allowed) = commands.pop(0)
        assert args[1]==action
        if action!='inspect':
            assert '--cleanenv' in args and '--no-mount' in args
            assert args[-len(expected):] == expected if expected else True
        else:
            assert args[2]=='--json'
        kwargs['stdout'].write(outputs[name]['stdout'].encode())
        return SimpleNamespace(returncode=outputs[name]['exit_code'])
    monkeypatch.setattr(cb.subprocess,'run',run)
    return calls


@pytest.fixture
def build_layout(layout, monkeypatch):
    root,alpine,raw = configured(layout)
    monkeypatch.setattr(ar,'git_commit',lambda repo:'fixture-revision')
    local=root.parent/'local'; local.mkdir()
    monkeypatch.setenv('SLURM_SCRATCH',str(local))
    real_check_output=subprocess.check_output
    monkeypatch.setattr(cb.subprocess,'check_output',lambda args,**kw:'xfs\n' if args[0]=='findmnt' else real_check_output(args,**kw))
    monkeypatch.setattr(cb.shutil,'disk_usage',lambda path:SimpleNamespace(free=100*1024**3))
    return root,alpine,raw


@pytest.mark.parametrize('prefix', ['PROFILE','PREPROCESS'])
def test_managed_definitions_and_probe_contract(prefix):
    directory,record,sha,spec = release_data(BASE,prefix)
    recipe = (directory/'managed.def').read_text()
    assert 'From: mambaorg/micromamba@'+record['base_image']['digest'] in recipe
    assert '--notest' not in recipe and '%test' in recipe
    assert '--file /opt/' in recipe
    if prefix=='PREPROCESS':
        assert '--freeze-installed' not in recipe and 'micromamba --no-rc install' not in recipe
        assert 'previous-conda-explicit' not in recipe
    else:
        assert 'bypass-dependencies-install' in recipe
    ci.validate_outputs(directory,record,spec,evidence(directory,record,spec))


def test_status_independent_selection(layout,capsys):
    root,alpine,_ = configured(layout)
    site(root,PROFILE_VERSION='v999',PROFILE_SIF='CHANGE_ME')
    assert invoke(layout,'container','status','--kind','preprocessing')==0
    rows=json.loads(capsys.readouterr().out)['containers']
    assert len(rows)==1 and rows[0]['kind']=='preprocessing' and rows[0]['state']=='ready'
    cfg=pc.load_project(root,'container-status',alpine,prefixes=('PREPROCESS',))
    assert list(cfg.verify_images())==[str(root.parent/'qc.sif')]
    assert invoke(layout,'container','status','--kind','profiling')==2


def test_ready_no_jobs_and_selection(build_layout):
    root,alpine,raw=build_layout
    assert cb.create(root,tuple(cr.KINDS),alpine)==[]
    assert not list((root/'runs').iterdir())
    site(root,PROFILE_VERSION='v999',PROFILE_SIF='CHANGE_ME',NEXTFLOW_MODULE='CHANGE_ME')
    assert cb.create(root,('PREPROCESS',),alpine)==[]
    assert not list((root/'runs').iterdir())


@pytest.mark.parametrize('prefix',['PROFILE','PREPROCESS'])
def test_build_publish_approve_and_detect_tampering(build_layout,monkeypatch,prefix):
    root,alpine,raw=build_layout
    image=root.parent/('profile.sif' if prefix=='PROFILE' else 'qc.sif')
    other=root.parent/('qc.sif' if prefix=='PROFILE' else 'profile.sif')
    original=other.read_bytes(); image.unlink()
    before={p.name:p.read_bytes() for p in raw.iterdir()}
    directory,record,sha,spec=release_data(alpine,prefix)
    if prefix=='PROFILE':
        monkeypatch.setattr(cb,'source_download',lambda source,dest:dest.write_bytes(b'synthetic source'))
    runs=cb.create(root,tuple(cr.KINDS),alpine)
    assert len(runs)==1 and record['kind'] in runs[0].name
    run=runs[0]
    # Queued controller must not need current settings or the legacy site file.
    values=pc.parse_site((root/'config/site.env').read_bytes())
    (root/'config/site.env').write_text('invalid (')
    (alpine/'site.env').write_text('bad legacy (')
    monkeypatch.setenv('APPTAINER_BINDPATH',str(raw))
    calls=simulate_tools(monkeypatch,directory,record,spec)
    cb.execute(run,alpine)
    assert len(calls)==1+len(ci.commands(directory,record,spec))
    assert db.read_json(run/'installation-complete.json')[0]['image_sha256']==db.hash_file(image)
    assert cr.verify(alpine,values,prefix,image)[prefix.lower()+'_approval']['method']=='managed-build'
    assert ci.manifest_path(image).is_file() and image.stat().st_nlink==1
    assert other.read_bytes()==original and {p.name:p.read_bytes() for p in raw.iterdir()}==before
    assert not (root.parent/'db').exists()
    assert not list((root.parent/'local').iterdir())
    # Repeat with captured settings: no build or writes.
    cb.execute(run,alpine)
    assert len(calls)==1+len(ci.commands(directory,record,spec))
    image.write_bytes(b'changed')
    with pytest.raises(lp.PreflightError,match='does not match'):
        cr.verify(alpine,values,prefix,image)


@pytest.mark.parametrize('bad',['conda_inventory','executable_checksums','version:fastp','selftest','inspection','script:preprocessing_report.py'])
def test_bad_evidence_refused(build_layout,monkeypatch,bad):
    root,alpine,raw=build_layout
    image=root.parent/'qc.sif'; image.unlink()
    directory,record,sha,spec=release_data(alpine,'PREPROCESS')
    run,=cb.create(root,('PREPROCESS',),alpine)
    simulate_tools(monkeypatch,directory,record,spec,corrupt=bad)
    with pytest.raises((lp.PreflightError,db.DatabaseError)):
        cb.execute(run,alpine)
    assert not image.exists() and not ci.manifest_path(image).exists()
    assert (run/'build/candidate.sif').is_file()


def test_failed_build_and_busy_lock(build_layout,monkeypatch):
    root,alpine,raw=build_layout
    image=root.parent/'qc.sif'; image.unlink()
    directory,record,sha,spec=release_data(alpine,'PREPROCESS')
    run,=cb.create(root,('PREPROCESS',),alpine)
    calls=simulate_tools(monkeypatch,directory,record,spec,fail_build=True)
    with ci.lock_path(image).open('xb') as held:
        fcntl.flock(held,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(db.BusyError):
            cb.execute(run,alpine)
    assert not calls
    with pytest.raises(subprocess.CalledProcessError):
        cb.execute(run,alpine)
    assert len(calls)==1 and not image.exists() and not ci.manifest_path(image).exists()


def test_orphan_manifest_and_unapproved_image_never_overwrite(build_layout):
    root,alpine,raw=build_layout
    image=root.parent/'qc.sif'; image.unlink()
    manifest=ci.manifest_path(image); manifest.write_text('{}')
    with pytest.raises(pc.ConfigError,match='never overwrite'):
        cb.create(root,('PREPROCESS',),alpine)
    assert manifest.read_text()=='{}' and not image.exists()
    manifest.unlink(); image.write_bytes(b'unknown')
    with pytest.raises(pc.ConfigError,match='never overwrite'):
        cb.create(root,('PREPROCESS',),alpine)
    assert image.read_bytes()==b'unknown' and not list((root/'runs').iterdir())


def test_manifest_with_checksum_only_refused(build_layout):
    root,alpine,raw=build_layout
    image=root.parent/'qc.sif'; image.write_bytes(b'unknown')
    directory,record,sha,spec=release_data(alpine,'PREPROCESS')
    ci.manifest_path(image).write_bytes(db.canonical(ci.manifest(record,sha,db.hash_file(image),{})))
    with pytest.raises(lp.PreflightError,match='Incomplete'):
        cr.verify(alpine,pc.parse_site((root/'config/site.env').read_bytes()),'PREPROCESS',image)


def test_protect_sidecar_paths_and_snapshot(build_layout):
    root,alpine,raw=build_layout
    image=root.parent/'qc.sif'; image.unlink()
    # A lock path symlink into raw data must not be followed.
    ci.lock_path(image).symlink_to(raw/'read.fastq.gz')
    with pytest.raises(pc.ConfigError,match='overlaps protected'):
        cb.create(root,('PREPROCESS',),alpine)
    ci.lock_path(image).unlink()
    run,=cb.create(root,('PREPROCESS',),alpine)
    (run/'settings.env').write_text('malicious')
    with pytest.raises(pc.ConfigError,match='Changed snapshot'):
        cb.verify(run,alpine)
    assert (raw/'read.fastq.gz').read_bytes()==b'untouched synthetic bytes'


def test_source_download_verifies_bytes(build_layout,monkeypatch):
    root,alpine,raw=build_layout
    data=b'locked-source'
    source={'filename':'source.tar.gz','url':'https://files.pythonhosted.org/source.tar.gz',
            'size_bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}
    class Response(io.BytesIO):
        def geturl(self): return source['url']
    monkeypatch.setattr(cb.urllib.request,'urlopen',lambda *a,**kw:Response(data))
    cb.source_download(source,root.parent/'source.tar.gz')
    assert (root.parent/'source.tar.gz').read_bytes()==data
    (root.parent/'source.tar.gz').unlink()
    source['sha256']='0'*64
    with pytest.raises(lp.PreflightError,match='checksum mismatch'):
        cb.source_download(source,root.parent/'source.tar.gz')


def test_cli_prepare_dispatch(layout,monkeypatch):
    root,alpine,_=configured(layout)
    import project_cli as cli
    calls=[]
    monkeypatch.setattr(cli.subprocess,'run',lambda args:(calls.append(args) or SimpleNamespace(returncode=7)))
    assert invoke(layout,'container','prepare','--kind','preprocessing')==7
    assert calls==[['bash',str(alpine/'project_container.sh'),str(root),'PREPROCESS']]


def test_managed_runtime_checks_before_use(engine,monkeypatch):
    c,root=engine
    image=c.base/'qc.sif'; image.write_bytes(b'managed synthetic qc')
    directory,record,sha,spec=release_data(c.here,'PREPROCESS')
    ci.manifest_path(image).write_bytes(db.canonical(ci.manifest(record,sha,db.hash_file(image),evidence(directory,record,spec))))
    run=create_analysis(engine)
    calls=simulate_tools(monkeypatch,directory,record,spec,corrupt='selftest')
    with pytest.raises(lp.PreflightError,match='functional self-test'):
        cb.verify_use(run,c.here,'analysis')
    assert len(calls)==len(ci.commands(directory,record,spec))
    assert not (run/'container-validation-preprocessing/validation.json').exists()
    # A new run checks the managed QC image again, never reruns the archived profile.
    monkeypatch.undo()
    second=create_analysis(engine)
    calls=simulate_tools(monkeypatch,directory,record,spec)
    cb.verify_use(second,c.here,'analysis')
    assert len(calls)==len(ci.commands(directory,record,spec))
    assert (second/'container-validation-preprocessing/validation.json').is_file()
    assert not (second/'container-validation-profiling').exists()


def test_two_missing_independent_snapshots(build_layout):
    root,alpine,raw=build_layout
    for name in ('profile.sif','qc.sif'):
        (root.parent/name).unlink()
    runs=cb.create(root,tuple(cr.KINDS),alpine)
    assert len(runs)==2
    records=[db.read_json(run/'snapshot.json')[0] for run in runs]
    assert [record['prefix'] for record in records]==['PROFILE','PREPROCESS']
    assert len({record['image'] for record in records})==2
    assert not (root.parent/'db').exists()


def test_interrupted_publication_blocks_retry(build_layout,monkeypatch):
    root,alpine,raw=build_layout
    image=root.parent/'qc.sif'; image.unlink()
    directory,record,sha,spec=release_data(alpine,'PREPROCESS')
    candidate=root.parent/'candidate.sif'; candidate.write_bytes(b'new synthetic')
    original_link=os.link
    def fail_second(src,dst):
        if dst==image: raise OSError('simulated interruption')
        return original_link(src,dst)
    monkeypatch.setattr(os,'link',fail_second)
    with pytest.raises(OSError,match='interruption'):
        cb.install(image,candidate,record,sha,evidence(directory,record,spec),db.hash_file(candidate))
    assert not image.exists() and ci.manifest_path(image).is_file()
    with pytest.raises(pc.ConfigError,match='never overwrite'):
        cb.create(root,('PREPROCESS',),alpine)


def test_managed_reference_only_checks_profile(engine,monkeypatch):
    import project_db as pdb
    c,root=engine
    image=c.image; image.write_bytes(b'new synthetic profiling')
    directory,record,sha,spec=release_data(c.here,'PROFILE')
    ci.manifest_path(image).write_bytes(db.canonical(ci.manifest(record,sha,db.hash_file(image),evidence(directory,record,spec))))
    run=pdb.create(root,c.here)
    calls=simulate_tools(monkeypatch,directory,record,spec)
    cb.verify_use(run,c.here,'db')
    assert len(calls)==len(ci.commands(directory,record,spec))
    assert (run/'container-validation-profiling/validation.json').is_file()
    assert not (run/'container-validation-preprocessing').exists()
    assert not c.m.root.exists()


@pytest.mark.parametrize('failure',[False,True])
def test_shell_controller_build(engine,failure):
    c,root=engine
    image=c.base/'qc.sif'; image.unlink()
    shutil.copyfile(BASE/'project_container.sh',c.here/'project_container.sh')
    catalog=c.here/'containers/preprocessing/v1'
    spec_file=catalog/'build.json'
    spec=json.loads(spec_file.read_text()); spec['min_build_free_gib']=1
    spec_file.write_text(json.dumps(spec))
    release_file=catalog/'release.json'; record=json.loads(release_file.read_text())
    record['evidence']['build.json']=db.hash_file(spec_file); release_file.write_text(json.dumps(record))
    env,log=c.shell_fixture()
    local=c.base/'local-scratch'; local.mkdir()
    env['SLURM_SCRATCH']=str(local)
    finder=c.base/'tools/findmnt'; finder.write_text('#!/bin/bash\necho xfs\n'); finder.chmod(0o755)
    directory,record,sha,spec=release_data(c.here,'PREPROCESS')
    outputs=evidence(directory,record,spec)
    calls=[(name,action,args,outputs[name]) for name,(action,args,_) in ci.commands(directory,record,spec).items()]
    data=c.base/'fake-probes.json'; data.write_text(json.dumps(calls))
    counter=c.base/'probe-count'; counter.write_text('0')
    env.update(MOCK_PROBES=str(data),MOCK_COUNTER=str(counter),MOCK_BUILD_FAIL=str(int(failure)))
    # Actual Bash submission and controller; only Slurm and Apptainer mocked.
    tool=c.base/'tools/apptainer'
    tool.write_text('''#!/usr/bin/env python3
import os,sys,json
from pathlib import Path
args=sys.argv[1:]
if args==['--version']:
    print('apptainer fixture'); sys.exit(0)
if args[0]=='build':
    assert '--fakeroot' in args and '--notest' not in args
    if os.environ['MOCK_BUILD_FAIL']=='1': sys.exit(9)
    Path(args[-2]).write_bytes(b'shell fixture new qc'); sys.exit(0)
counter=Path(os.environ['MOCK_COUNTER']); i=int(counter.read_text()); counter.write_text(str(i+1))
name,action,expected,output=json.loads(Path(os.environ['MOCK_PROBES']).read_text())[i]
assert args[0]==action,(args,action)
if action!='inspect':
    assert '--cleanenv' in args and '--no-mount' in args
    if expected: assert args[-len(expected):]==expected
sys.stdout.write(output['stdout']); sys.exit(output['exit_code'])
''')
    before=c.read.read_bytes()
    out=subprocess.run(['bash',str(c.here/'project_container.sh'),str(root),'PREPROCESS'],env=env,text=True,capture_output=True)
    assert out.returncode==(2 if failure else 0),out.stdout+'\n'+out.stderr
    run=next((root/'runs/infrastructure').iterdir())
    assert (run/'controller.exit').read_text().strip()==str(out.returncode)
    assert not log.exists() and not c.m.root.exists() and c.read.read_bytes()==before
    assert not list(local.iterdir())
    assert image.exists()==(not failure)
    assert (run/'installation-complete.json').exists()==(not failure)
    if not failure:
        assert 'CONTAINER_PREPARATION_PASSED' in out.stdout
        assert int(counter.read_text())==len(calls)


def test_nonlocal_or_insufficient_scratch_refused(build_layout,monkeypatch):
    root,alpine,raw=build_layout
    (root.parent/'qc.sif').unlink()
    run,=cb.create(root,('PREPROCESS',),alpine)
    _,_,_,spec=release_data(alpine,'PREPROCESS')
    monkeypatch.delenv('SLURM_TMPDIR',raising=False)
    monkeypatch.setattr(cb.subprocess,'check_output',lambda *a,**kw:'lustre\n')
    with pytest.raises(lp.PreflightError,match='Unsupported local build filesystem'):
        cb.local_scratch(run,alpine,spec)
    monkeypatch.setattr(cb.subprocess,'check_output',lambda *a,**kw:'xfs\n')
    monkeypatch.setattr(cb.shutil,'disk_usage',lambda path:SimpleNamespace(free=1))
    with pytest.raises(lp.PreflightError,match='GiB free'):
        cb.local_scratch(run,alpine,spec)
    assert not list((root.parent/'local').iterdir())
    assert not (run/'local-build-storage.json').exists()


def test_candidate_identity_bound_to_validation(build_layout):
    root,alpine,raw=build_layout
    image=root.parent/'qc.sif'; image.unlink()
    directory,record,sha,spec=release_data(alpine,'PREPROCESS')
    candidate=root.parent/'candidate.sif'; candidate.write_bytes(b'validated fixture')
    digest=db.hash_file(candidate); candidate.write_bytes(b'changed fixture')
    with pytest.raises(lp.PreflightError,match='changed after validation'):
        cb.install(image,candidate,record,sha,evidence(directory,record,spec),digest)
    assert not image.exists() and not ci.manifest_path(image).exists()
