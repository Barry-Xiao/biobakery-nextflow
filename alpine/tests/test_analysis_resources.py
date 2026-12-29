"""Resource-only schema and rendering tests; no Nextflow or Slurm invocation."""
import copy
import json
from pathlib import Path
import sys
import unittest
from fixture_paths import safe_temporary_directory

BASE=Path(__file__).absolute().parents[1]
# render() only constructs text; it does not read the included config files.
# Use a synthetic safe path, independent of the checkout's ACCESS username.
RENDER_BASE=Path('/tmp/biobakery-resource-test/alpine')
sys.path.insert(0,str(BASE/'bin'))
import analysis_resources as ar


class ResourceTests(unittest.TestCase):
    def setUp(self):
        self.data=ar.load(BASE/'tests/fixtures/resources.json')

    def test_operational_template_valid(self):
        # Validate the shipped (possibly site-tuned) template, not its defaults.
        ar.load(BASE/'conf/resources-benchmark.json')

    def test_expected_phases_and_resources(self):
        self.assertEqual(set(self.data)-{'schema_version'},set(ar.PHASES))
        self.assertEqual(ar.validate(self.data),self.data)

    def test_exact_schema_and_integer_values(self):
        for key,value in [('cpus',True),('cpus',0),('memory_gib','48G'),('memory_gib',251),('time_minutes',10081),('max_forks',self.data['preprocessing']['queue_size']+1),('threshold',90)]:
            d=copy.deepcopy(self.data); d['preprocessing']['processes']['PREPROCESS_SAMPLE'][key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError): ar.validate(d)
        for key in ('science','extra'):
            d=copy.deepcopy(self.data); d[key]={}
            with self.subTest(key=key),self.assertRaises(ValueError): ar.validate(d)
        d=copy.deepcopy(self.data); del d['analysis']['processes']['humann']
        with self.assertRaises(ValueError): ar.validate(d)

    def test_queue_and_cohort_constraints(self):
        for key,value in [('queue_size',0),('queue_size',200),
                          ('submit_rate_per_minute',0),('submit_rate_per_minute',61)]:
            d=copy.deepcopy(self.data); d['analysis'][key]=value
            with self.subTest(key=key),self.assertRaises(ValueError): ar.validate(d)
        d=copy.deepcopy(self.data)
        d['analysis']['queue_size']=d['analysis']['processes']['humann']['max_forks']-1
        with self.assertRaisesRegex(ValueError, r'analysis.humann.max_forks'): ar.validate(d)
        d=copy.deepcopy(self.data); d['analysis']['processes']['humann_join']['max_forks']=2
        with self.assertRaisesRegex(ValueError, r'analysis.humann_join.max_forks'): ar.validate(d)

    def test_tunable_queue_forks_and_submission_rate(self):
        # Exercise current validator policy boundaries independently of defaults.
        for queue,rate in ((1,1),(6,13),(50,30),(100,60),(199,60)):
            with self.subTest(queue=queue,rate=rate):
                d=copy.deepcopy(self.data)
                for phase in ar.PHASES:
                    d[phase]['queue_size']=queue
                    d[phase]['submit_rate_per_minute']=rate
                    for name,r in d[phase]['processes'].items():
                        r['max_forks']=queue if name in ar.SAMPLE_PROCESSES else 1
                ar.validate(d)
                for phase in ar.PHASES:
                    text=ar.render(d,RENDER_BASE,phase)
                    self.assertIn(f'queueSize = {queue}\n',text)
                    self.assertIn(f"submitRateLimit = '{rate}/1min'",text)
                    for name,r in d[phase]['processes'].items():
                        block=text.split(f"withName: '{name}' {{",1)[1].split('}',1)[0]
                        self.assertIn(f"maxForks = {r['max_forks']}\n",block)
                for phase,names in ar.PHASES.items():
                    for name in names:
                        invalid=copy.deepcopy(d)
                        invalid[phase]['processes'][name]['max_forks']=(queue+1 if name in ar.SAMPLE_PROCESSES else 2)
                        with self.assertRaisesRegex(ValueError, r'max_forks'): ar.validate(invalid)

    def test_alpine_job_budget_each_phase(self):
        # Explicit documented boundary, independent of operational defaults.
        self.assertEqual(ar.MAX_CHILD_JOBS, 199)
        for phase in ar.PHASES:
            d=copy.deepcopy(self.data)
            d[phase]['queue_size']=199
            ar.validate(d)
            d[phase]['queue_size']=200
            with self.subTest(phase=phase), self.assertRaisesRegex(ValueError, r'queue_size: integer 1\.\.199 required'):
                ar.validate(d)

    def test_duplicates_rejected(self):
        with safe_temporary_directory() as tmp:
            p=Path(tmp)/'resources.json'; p.write_text('{"schema_version":1,"schema_version":1}')
            with self.assertRaisesRegex(ValueError,'Duplicate resource key'): ar.load(p)

    def test_phase_specific_selectors_and_qos_boundary(self):
        d=copy.deepcopy(self.data)
        for phase in ar.PHASES:
            text=ar.render(d,RENDER_BASE,phase)
            self.assertIn("includeConfig '"+str(RENDER_BASE)+"/conf/alpine-common.config'",text)
            for other,names in ar.PHASES.items():
                for name in names:
                    self.assertEqual(f"withName: '{name}'" in text,phase==other)
        a=ar.render(d,RENDER_BASE,'analysis')
        self.assertIn('alpine_analysis {',a); self.assertIn('ext.research_profile = true',a)
        self.assertIn('time = 1440.min',a); self.assertNotIn('SLURM_LONG_QOS',a)
        d['analysis']['processes']['humann']['time_minutes']=1441
        self.assertEqual(ar.render(d,RENDER_BASE,'analysis').count('SLURM_LONG_QOS'),1)
        self.assertIn("container = System.getenv('PREPROCESS_SIF')",ar.render(d,RENDER_BASE,'preprocessing'))
        self.assertNotIn('PREPROCESS_SIF',ar.render(d,RENDER_BASE,'functional_tables'))

    def test_snapshot_roundtrip_and_unsafe_path(self):
        with safe_temporary_directory() as tmp:
            p=Path(tmp); ar.snapshot(self.data,p,RENDER_BASE)
            self.assertEqual(set(x.name for x in p.iterdir()),set(ar.SNAPSHOTS))
            self.assertEqual(ar.load(p/'resources.json'),self.data)
            for phase in ar.PHASES:
                self.assertEqual((p/f'resources-{phase}.config').read_text(),ar.render(self.data,RENDER_BASE,phase))
        for unsafe in ("/tmp/bad'path", '/scratch/alpine/user@xsede.org/repo/alpine', '/tmp/with space/alpine'):
            with self.subTest(path=unsafe), self.assertRaisesRegex(ValueError, 'Unsafe configuration path'):
                ar.render(self.data,unsafe,'analysis')

    def test_shared_runtime_does_not_import_profiling_selectors(self):
        self.assertNotIn('withName:',(BASE/'conf/alpine-common.config').read_text())
        for name in ('preprocessing','integration-probe','functional-tables'):
            text=(BASE/f'conf/{name}.config').read_text()
            self.assertIn("includeConfig 'alpine-common.config'",text)
            self.assertNotIn("includeConfig 'alpine.config'",text)

if __name__=='__main__': unittest.main()
