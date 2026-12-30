"""Small pilot fixtures; no real data, Slurm, Nextflow or Apptainer execution."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch
from fixture_paths import safe_temporary_directory
BASE=Path(__file__).absolute().parents[1]
sys.path.insert(0,str(BASE/'bin'))
import analysis_run as ar
import launcher_preflight as lp
import database_manager as db
from test_database_manager import BUILDER


class PilotTests(unittest.TestCase):
    def setUp(self):
        tmp=safe_temporary_directory(); self.addCleanup(tmp.cleanup); self.base=Path(tmp.name)
        self.repo=self.base/'repo'; self.here=self.repo/'alpine'; locks=self.here/'conf/references'; locks.mkdir(parents=True)
        shutil.copyfile(BASE/'conf/smoke.yaml',self.here/'conf/smoke.yaml')
        shutil.copyfile(BASE/'conf/functional-pilot.yaml',self.here/'conf/functional-pilot.yaml')
        shutil.copyfile(BASE/'conf/preprocessing-pilot.json',self.here/'conf/preprocessing-pilot.json')
        components={}
        for name in ('metaphlan','host','chocophlan','uniref90','utility_mapping'):
            components[name]={'path':'references/'+name,'version':'toy','required':['index.bin'],
                'sources':[{'name':'source.txt','url':'https://example.invalid/toy','verification':'pinned_sha256','sha256':hashlib.sha256(('source-'+name).encode()).hexdigest()}],
                'validation_checks':['toy_alignment']}
        (locks/'v1.yaml').write_text(json.dumps({'schema_version':1,'reference_version':'v1','build_enabled':True,'software':{'bowtie2':'2.5.5'},'components':components}))
        subprocess.run(['git','init','-q',str(self.repo)],check=True)
        subprocess.run(['git','-C',str(self.repo),'add','.'],check=True)
        subprocess.run(['git','-C',str(self.repo),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','fixture'],check=True)
        self.raw=self.base/'raw'; self.raw.mkdir(); self.read=self.raw/'s.fq'; self.read.write_text('@r\nA\n+\nI\n')
        self.sheet=self.base/'sheet.csv'; self.sheet.write_text(f'sample,assay,read_1,read_2\ns,mgx,{self.read},\n')
        self.image=self.base/'test.sif'; self.image.write_bytes(b'sif')
        Path(str(self.image)+'.sha256').write_text(hashlib.sha256(b'sif').hexdigest()+'  test.sif\n')
        self.env=dict(DB_ROOT=str(self.base/'db'),DB_VERSION='v1',RUN_ROOT=str(self.base/'runs'),PROFILE_SIF=str(self.image),NEXTFLOW_BIN='nextflow',NEXTFLOW_MODULE='nextflow/25.10.2',NXF_VER='25.10.2',SLURM_ACCOUNT='test',SLURM_PARTITION='acpu',SLURM_QOS='cpu-normal',SLURM_LONG_QOS='cpu-long',CONTROLLER_CPUS='2',CONTROLLER_MEM='8G',CONTROLLER_TIME='7-00:00:00',QUEUE_SIZE='50',BIND_ROOTS=str(self.base))
        self.m=db.Manager(Path(self.env['DB_ROOT']),lock_dir=locks)

    def plan(self):
        with patch.object(lp.db,'Manager',return_value=self.m): return lp.inspect_site(self.env,self.here,self.sheet)

    def create(self,**kwargs):
        import contextlib,io
        buf=io.StringIO()
        with contextlib.redirect_stdout(buf): ar.create(self.env,self.here,self.sheet,self.plan(),**kwargs)
        return Path(buf.getvalue().strip())

    def test_unique_run_and_snapshots(self):
        parent=self.base/'custom'; a=self.create(outdir=str(parent),name='demo',integration_only=True); b=self.create(outdir=str(parent),name='demo')
        self.assertEqual(a.parent,parent); self.assertNotEqual(a,b); self.assertTrue(a.name.startswith('demo_'))
        self.assertEqual(ar.verify(a,self.here)['mode'],'integration_only'); self.assertEqual((a/'samplesheet.csv').read_bytes(),self.sheet.read_bytes())
        self.assertFalse(self.m.root.exists()); self.assertEqual(list(self.raw.iterdir()),[self.read])

    def test_functional_pilot_snapshot(self):
        run=self.create(functional_pilot=True)
        identity=ar.verify(run,self.here)
        self.assertEqual(identity['mode'],'functional_pilot')
        self.assertIn('functional-pilot.yaml',identity['files'])
        self.assertFalse((run/'smoke.yaml').exists())
        self.assertIn('--nucleotide-subject-coverage-threshold 50',(run/'functional-pilot.yaml').read_text())
        (run/'functional-pilot.yaml').write_text('modified')
        with self.assertRaisesRegex(lp.PreflightError,'Run input changed'): ar.verify(run,self.here)
        with self.assertRaisesRegex(lp.PreflightError,'Conflicting pilot modes'): self.create(integration_only=True,functional_pilot=True)

    def test_preprocessing_pilot_snapshot_and_qc_image(self):
        with self.assertRaisesRegex(lp.PreflightError,'PREPROCESS_SIF'): self.create(preprocessing_pilot=True)
        self.env['PREPROCESS_SIF']=str(self.image)
        with self.assertRaisesRegex(lp.PreflightError,'separate QC image'): self.create(preprocessing_pilot=True)
        qc=self.base/'qc.sif'; qc.write_bytes(b'qc'); Path(str(qc)+'.sha256').write_text(hashlib.sha256(b'qc').hexdigest()+'  qc.sif\n')
        self.env['PREPROCESS_SIF']=str(qc)
        run=self.create(preprocessing_pilot=True)
        self.assertEqual(ar.verify(run,self.here)['mode'],'preprocessing_pilot')
        self.assertIn('preprocessing-pilot.json',ar.verify(run,self.here)['files'])
        ar.check_qc_image(run,self.here,self.env)
        qc.write_bytes(b'changed'); Path(str(qc)+'.sha256').write_text(hashlib.sha256(b'changed').hexdigest()+'  qc.sif\n')
        with self.assertRaisesRegex(lp.PreflightError,'QC image changed'): ar.check_qc_image(run,self.here,self.env)
        with self.assertRaisesRegex(lp.PreflightError,'Conflicting pilot modes'): self.create(preprocessing_pilot=True,functional_pilot=True)

    def test_integrated_pilot_snapshots_both_profiles(self):
        qc=self.base/'qc.sif'; qc.write_bytes(b'qc'); Path(str(qc)+'.sha256').write_text(hashlib.sha256(b'qc').hexdigest()+'  qc.sif\n')
        self.env['PREPROCESS_SIF']=str(qc)
        run=self.create(integrated_pilot=True)
        identity=ar.verify(run,self.here)
        self.assertEqual(identity['mode'],'integrated_pilot')
        self.assertTrue({'functional-pilot.yaml','preprocessing-pilot.json'}<=set(identity['files']))
        ar.check_qc_image(run,self.here,self.env)
        with self.assertRaisesRegex(lp.PreflightError,'Conflicting pilot modes'): self.create(integrated_pilot=True,preprocessing_pilot=True)
        (run/'preprocessing-pilot.json').write_text('modified')
        with self.assertRaisesRegex(lp.PreflightError,'Run input changed'): ar.verify(run,self.here)

    def test_full_depth_plan_snapshot_and_guard(self):
        qc=self.base/'qc.sif'; qc.write_bytes(b'qc'); Path(str(qc)+'.sha256').write_text(hashlib.sha256(b'qc').hexdigest()+'  qc.sif\n')
        self.env['PREPROCESS_SIF']=str(qc)
        resource_path=self.base/'resources.json'; shutil.copyfile(BASE/'tests/fixtures/resources.json',resource_path)
        for i in range(4):
            f=self.raw/f'x{i}.fq'; f.write_text('@r\nA\n+\nI\n')
            with self.sheet.open('a') as out: out.write(f'x{i},mgx,{f},\n')
        with self.assertRaisesRegex(lp.PreflightError,'limited to three'): self.create()
        with self.assertRaisesRegex(lp.PreflightError,'requires --reads-root'): self.create(analysis_plan=True,resource_path=str(resource_path))
        run=self.create(analysis_plan=True,resource_path=str(resource_path),reads_root=str(self.raw))
        identity=ar.verify(run,self.here)
        self.assertEqual(identity['mode'],'analysis_plan')
        self.assertEqual(ar.lp.check_sheet.validate(run/'samplesheet.csv'),5)
        self.assertEqual(json.loads((run/'resources.json').read_text()),json.loads(resource_path.read_text()))
        self.assertFalse((run/'controller.started').exists())
        self.assertEqual((run/'functional-pilot.yaml').read_bytes(),(BASE/'conf/functional-pilot.yaml').read_bytes())
        self.assertEqual((run/'preprocessing-pilot.json').read_bytes(),(BASE/'conf/preprocessing-pilot.json').read_bytes())
        self.assertIn('resources-analysis.config',identity['files'])
        (run/'resources-analysis.config').write_text('modified')
        with self.assertRaisesRegex(lp.PreflightError,'Run input changed'): ar.verify(run,self.here)

    def test_full_depth_plan_requires_resource_file_and_unique_inodes(self):
        with self.assertRaisesRegex(lp.PreflightError,'Resource file is required'): self.create(analysis_plan=True,reads_root=str(self.raw))
        link=self.raw/'hardlink.fq'; os.link(self.read,link)
        with self.sheet.open('a') as f: f.write(f'other,mgx,{link},\n')
        with self.assertRaisesRegex(lp.PreflightError,'inode reused'): ar.input_paths(self.sheet,str(self.raw),True)

    def test_full_depth_execution_snapshot(self):
        qc=self.base/'qc.sif'; qc.write_bytes(b'qc'); Path(str(qc)+'.sha256').write_text(hashlib.sha256(b'qc').hexdigest()+'  qc.sif\n')
        self.env['PREPROCESS_SIF']=str(qc)
        resource=self.base/'resources.json'; shutil.copyfile(BASE/'tests/fixtures/resources.json',resource)
        for i in range(4):
            f=self.raw/f'x{i}.fq'; f.write_text('@r\nA\n+\nI\n')
            with self.sheet.open('a') as out: out.write(f'x{i},mgx,{f},\n')
        opts=dict(resource_path=str(resource),reads_root=str(self.raw))
        with self.assertRaisesRegex(lp.PreflightError,'requires --reads-root'): self.create(analysis=True,resource_path=str(resource))
        with self.assertRaisesRegex(lp.PreflightError,'Conflicting pilot modes'): self.create(analysis=True,analysis_plan=True,**opts)
        run=self.create(analysis=True,**opts)
        test=self.create(analysis_test=True,**opts)
        identity=ar.verify(run,self.here); self.assertEqual(identity['mode'],'analysis')
        self.assertEqual(identity['files'],ar.verify(test,self.here)['files'])
        self.assertEqual(ar.lp.check_sheet.validate(run/'samplesheet.csv'),5)
        self.assertEqual(json.loads((run/ar.EXECUTION_OPTIONS).read_text()),{'source_runs':None})
        self.assertTrue((run/'controller.lock').is_file())
        self.assertFalse((run/'controller.started').exists())
        self.assertFalse(self.m.root.exists())

    def test_raw_path_and_symlink_protection(self):
        alias=self.base/'alias'; alias.symlink_to(self.raw,target_is_directory=True)
        for target in (self.raw,self.raw/'sub',alias/'sub',self.m.root,self.repo/'outputs'):
            with self.subTest(target=target),self.assertRaises(lp.PreflightError): self.create(outdir=str(target))
        self.assertEqual(list(self.raw.iterdir()),[self.read]); self.assertFalse((self.raw/'sub').exists())

    def test_preflight_refuses_raw_temp_root(self):
        self.env['RUN_ROOT']=str(self.raw/'runs')
        with self.assertRaisesRegex(lp.PreflightError,'overlaps raw'): self.plan()
        self.assertFalse((self.raw/'runs').exists())

    def test_pilot_limit_and_wrong_qos_time(self):
        for i in range(4):
            f=self.raw/f'x{i}.fq'; f.write_text('toy')
            with self.sheet.open('a') as out: out.write(f'x{i},mgx,{f},\n')
        with self.assertRaisesRegex(lp.PreflightError,'limited to three'): self.create()
        self.sheet.write_text(f'sample,assay,read_1,read_2\ns,mgx,{self.read},\n'); self.env['CONTROLLER_TIME']='1-00:00:00'
        with self.assertRaisesRegex(lp.PreflightError,'cpu-long'): self.create()

    def test_snapshot_change_stops(self):
        run=self.create(); (run/'smoke.yaml').write_text('changed')
        with self.assertRaisesRegex(lp.PreflightError,'Run input changed'): ar.verify(run,self.here)

    def test_ready_readonly_bind_plan(self):
        for n in self.m.components: self.m.build_component(n,[sys.executable,'-c',BUILDER])
        initial=self.m.finalize(); run=self.create(integration_only=True)
        before={str(p):p.stat().st_mtime_ns for p in self.m.root.rglob('*')}
        with patch.object(ar.db,'Manager',return_value=self.m): ar.ready(run,self.here,self.env)
        plan=json.loads((run/'provenance/bind-plan.json').read_text())
        self.assertIn(f'{self.m.release}:/db:ro',plan['run_options']); self.assertIn(f'{self.raw}:{self.raw}:ro',plan['run_options'])
        self.assertIn(f'{run}:{run}:rw',plan['run_options']); self.assertEqual(plan['components']['metaphlan'],'/db/references/metaphlan/data')
        self.assertEqual(db.hash_file(run/'provenance/database-manifest.json'),initial['manifest_sha256']); self.assertEqual(before,{str(p):p.stat().st_mtime_ns for p in self.m.root.rglob('*')})

    def test_runtime_overrides_scoped(self):
        base=self.base/'runtime'; env=dict(os.environ,NXF_HOME='/bad@host',NXF_TEMP='/bad@host',NXF_WORK='/bad@host',APPTAINER_CACHEDIR='/bad@host',APPTAINER_TMPDIR='/bad@host',TMPDIR='/bad@host')
        # Remove unrelated injection variables from local synthetic shell.
        env={k:v for k,v in env.items() if not k.startswith(('APPTAINERENV_','SINGULARITYENV_'))}
        script='source "$1"; bb_runtime_env "$2" || exit; printf "%s\\n" "$NXF_HOME" "$NXF_TEMP" "$NXF_WORK" "$APPTAINER_CACHEDIR" "$APPTAINER_TMPDIR" "$TMPDIR"'
        out=subprocess.run(['bash','-c',script,'bash',str(BASE/'bin/runtime_env.sh'),str(base)],env=env,text=True,capture_output=True)
        self.assertEqual(out.returncode,0,out.stderr); self.assertEqual(len(out.stdout.splitlines()),6)
        for p in out.stdout.splitlines(): self.assertTrue(p.startswith(str(base)+'/') and Path(p).is_dir()); self.assertNotIn('@',p)
        env['APPTAINERENV_PATH']='bad'
        out=subprocess.run(['bash','-c',script,'bash',str(BASE/'bin/runtime_env.sh'),str(base)],env=env,text=True,capture_output=True)
        self.assertNotEqual(out.returncode,0); self.assertIn('APPTAINERENV_PATH',out.stderr)

    def shell_fixture(self,fail_probe=False):
        # The fake sbatch runs the controller synchronously; Nextflow records
        # invocation order and creates synthetic output, never parses DSL.
        for rel in ('run.sh','bin/controller.sh','bin/reference_phases.sh','bin/runtime_env.sh','bin/analysis_run.py','bin/launcher_preflight.py','bin/check_sheet.py','bin/database_manager.py','bin/analysis_resources.py'):
            dst=self.here/rel; dst.parent.mkdir(exist_ok=True,parents=True); shutil.copy2(BASE/rel,dst)
        subprocess.run(['git','-C',str(self.repo),'add','.'],check=True)
        subprocess.run(['git','-C',str(self.repo),'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','scripts'],check=True)
        (self.here/'site.env').write_text(''.join(f'{k}={v}\n' for k,v in self.env.items()))
        tools=self.base/'tools'; tools.mkdir(); log=self.base/'phases'
        def tool(name,body):
            p=tools/name; p.write_text(body); p.chmod(0o755)
        tool('sbatch','#!/bin/bash\nargs=("$@"); n=${#args[@]}; bash "${args[n-3]}" "${args[n-2]}" "${args[n-1]}"\n')
        tool('apptainer','#!/bin/bash\necho apptainer-test\n')
        tool('nextflow','#!/usr/bin/env python3\n'+r'''
import os,sys,json,subprocess
from pathlib import Path
args=sys.argv[1:]
for k in ('NXF_HOME','NXF_TEMP','NXF_WORK','APPTAINER_CACHEDIR','APPTAINER_TMPDIR'):
    assert '@' not in os.environ[k] and Path(os.environ[k]).is_dir(),k
if args==['-version']:
    print('version 25.10.2 build 10555'); sys.exit(0)
if 'config' in args:
    container=os.environ['PREPROCESS_SIF'] if 'resources-preprocessing.config' in args[args.index('-C')+1] else os.environ['PROFILE_SIF']
    vals={'process.executor':'slurm','process.container':container,'apptainer.enabled':'true','apptainer.autoMounts':'false','apptainer.runOptions':os.environ['BB_RUN_OPTIONS'],'params.metaphlan_db':os.environ['METAPHLAN_DB'],'params.humann_db_chocophlan':os.environ['CHOCO_DB'],'params.humann_db_protein':os.environ['UNIREF_DB'],'params.humann_db_utilitymapping':os.environ['UTILITY_DB'],'params.metaphlan_db_location':'container','params.humann_db_location':'container'}
    for k,v in vals.items(): print(k,'=',repr(v))
    sys.exit(0)
flow=Path(args[args.index('run')+1]).name
with open(os.environ['MOCK_LOG'],'a') as f: f.write(flow+'\n')
if flow=='acquire_reference_sources.nf':
    assert 'reference-acquire.config' in args[args.index('-C')+1]
elif flow=='prepare_reference_databases.nf':
    assert args[args.index('--require_acquired')+1]=='true'
    sys.path.insert(0,str(Path(args[args.index('--manager')+1]).parent))
    from database_manager import Manager
    m=Manager(os.environ['DB_ROOT'],os.environ['DB_VERSION'])
    for n in m.components: m.build_component(n,[sys.executable,'-c',os.environ['MOCK_BUILDER']])
    m.finalize()
elif flow=='probe_pilot_mounts.nf':
    if os.environ['MOCK_FAIL_PROBE']=='1': sys.exit(7)
    dest=Path(args[args.index('--report_dir')+1]); (dest/'mount-probe.json').write_text(json.dumps({'status':'passed','work_writable':True}))
else: raise AssertionError('profiling must not start in integration-only mode')
''')
        init=self.base/'bash-env'; init.write_text('module() { export NXF_HOME=/bad@host NXF_TEMP=/bad@host NXF_WORK=/bad@host APPTAINER_CACHEDIR=/bad@host APPTAINER_TMPDIR=/bad@host; }\n')
        env=dict(os.environ,BASH_ENV=str(init),PATH=str(tools)+':'+os.environ['PATH'],MOCK_LOG=str(log),MOCK_BUILDER=BUILDER,MOCK_FAIL_PROBE='1' if fail_probe else '0')
        return env,log

    def test_plan_only_shell_missing_references_does_not_submit(self):
        qc=self.base/'qc.sif'; qc.write_bytes(b'qc'); Path(str(qc)+'.sha256').write_text(hashlib.sha256(b'qc').hexdigest()+'  qc.sif\n')
        self.env['PREPROCESS_SIF']=str(qc)
        resource_path=self.base/'resources.json'; shutil.copyfile(BASE/'tests/fixtures/resources.json',resource_path)
        env,log=self.shell_fixture()
        out=subprocess.run(['bash',str(self.here/'run.sh'),'--input',str(self.sheet),'--analysis','--plan-only','--resources',str(resource_path),'--reads-root',str(self.raw)],env=env,text=True,capture_output=True)
        self.assertEqual(out.returncode,0,out.stderr+'\n'+out.stdout)
        self.assertIn('ANALYSIS_PLAN_ONLY_COMPLETED',out.stdout)
        self.assertIn('ANALYSIS_PLAN_CONFIGS_DEFERRED',out.stdout)
        self.assertFalse(log.exists())
        self.assertFalse(self.m.root.exists())
        run=next((Path(self.env['RUN_ROOT'])/'analysis').iterdir())
        self.assertFalse((run/'controller.started').exists())

    def test_plan_only_shell_ready_config_checks_no_submit(self):
        for n in self.m.components: self.m.build_component(n,[sys.executable,'-c',BUILDER])
        initial=self.m.finalize()
        qc=self.base/'qc.sif'; qc.write_bytes(b'qc'); Path(str(qc)+'.sha256').write_text(hashlib.sha256(b'qc').hexdigest()+'  qc.sif\n')
        self.env['PREPROCESS_SIF']=str(qc)
        resource_path=self.base/'resources.json'; shutil.copyfile(BASE/'tests/fixtures/resources.json',resource_path)
        env,log=self.shell_fixture()
        out=subprocess.run(['bash',str(self.here/'run.sh'),'--input',str(self.sheet),'--analysis','--plan-only','--resources',str(resource_path),'--reads-root',str(self.raw)],env=env,text=True,capture_output=True)
        self.assertEqual(out.returncode,0,out.stderr+'\n'+out.stdout)
        self.assertIn('ANALYSIS_PLAN_ONLY_COMPLETED',out.stdout)
        self.assertIn('ANALYSIS_PLAN_CONFIGS_PASSED',out.stdout)
        self.assertFalse(log.exists())
        self.assertEqual(self.m.status(),initial)
        run=next((Path(self.env['RUN_ROOT'])/'analysis').iterdir())
        self.assertFalse((run/'controller.started').exists())
        for name in ('nextflow-config.txt','preprocessing-config.txt','functional-tables-config.txt'):
            self.assertTrue((run/'provenance'/name).is_file())

    def test_controller_missing_route_then_seal_and_probe(self):
        env,log=self.shell_fixture()
        out=subprocess.run(['bash',str(self.here/'run.sh'),'--input',str(self.sheet),'--profiling-only','--integration-only'],env=env,text=True,capture_output=True)
        self.assertEqual(out.returncode,0,out.stderr+'\n'+out.stdout)
        self.assertIn('LAUNCHER_INTEGRATION_PASSED',out.stdout)
        self.assertEqual(log.read_text().splitlines(),['acquire_reference_sources.nf','prepare_reference_databases.nf','probe_pilot_mounts.nf'])
        self.assertEqual(self.m.status()['state'],'ready')

    def test_controller_ready_reuses_and_stops_on_failed_probe(self):
        for n in self.m.components: self.m.build_component(n,[sys.executable,'-c',BUILDER])
        initial=self.m.finalize(); env,log=self.shell_fixture(fail_probe=True)
        out=subprocess.run(['bash',str(self.here/'run.sh'),'--input',str(self.sheet),'--profiling-only','--integration-only'],env=env,text=True,capture_output=True)
        self.assertNotEqual(out.returncode,0); self.assertIn('REFERENCE_REUSE',out.stdout)
        self.assertNotIn('LAUNCHER_INTEGRATION_PASSED',out.stdout); self.assertEqual(log.read_text().splitlines(),['probe_pilot_mounts.nf'])
        self.assertEqual(self.m.status(),initial)


if __name__=='__main__': unittest.main()
