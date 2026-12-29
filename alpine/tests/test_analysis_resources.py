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
        self.data=ar.load(BASE/'conf/resources-benchmark.json')

    def test_expected_phases_and_resources(self):
        self.assertEqual(self.data['analysis']['processes']['humann']['time_minutes'],1440)
        self.assertEqual(self.data['preprocessing']['processes']['PREPROCESS_SAMPLE']['cpus'],8)
        self.assertEqual(set(self.data)-{'schema_version'},set(ar.PHASES))

    def test_exact_schema_and_integer_values(self):
        for key,value in [('cpus',True),('cpus',0),('memory_gib','48G'),('memory_gib',251),('time_minutes',10081),('max_forks',6),('threshold',90)]:
            d=copy.deepcopy(self.data); d['preprocessing']['processes']['PREPROCESS_SAMPLE'][key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError): ar.validate(d)
        for key in ('science','extra'):
            d=copy.deepcopy(self.data); d[key]={}
            with self.subTest(key=key),self.assertRaises(ValueError): ar.validate(d)
        d=copy.deepcopy(self.data); del d['analysis']['processes']['humann']
        with self.assertRaises(ValueError): ar.validate(d)

    def test_queue_and_cohort_constraints(self):
        for key,value in [('queue_size',101),('queue_size',1),('submit_rate_per_minute',0)]:
            d=copy.deepcopy(self.data); d['analysis'][key]=value
            with self.subTest(key=key),self.assertRaises(ValueError): ar.validate(d)
        d=copy.deepcopy(self.data); d['analysis']['processes']['humann_join']['max_forks']=2
        with self.assertRaises(ValueError): ar.validate(d)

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
