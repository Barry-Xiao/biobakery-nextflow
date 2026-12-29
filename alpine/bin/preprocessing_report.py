#!/usr/bin/env python3
"""Merge validated sample accounting and run MultiQC on QC reports only."""
import argparse
import csv
import json
from pathlib import Path
import subprocess
from preprocess_reads import require

FIELDS=['sample','layout','raw_reads','fastp_retained','quality_removed','human_direct_hits','phix_direct_hits',
        'human_pair_or_single_removed','phix_pair_or_single_removed','mixed_human_phix_pair_removed',
        'unmapped_partner_removed','contamination_removed','repeat_direct_hits','repeat_partner_removed','repeat_removed',
        'clean_pairs','clean_quality_orphan1','clean_quality_orphan2','clean_single_reads','clean_reads','clean_bases',
        'retention_percent','direct_human_percent_of_raw','mean_clean_length','host_seconds','trf_seconds','total_seconds','warnings']


def summarize(sheet,dirs,dest,*,report_inputs=None):
    with sheet.open(newline='') as f: ids=[r['sample'] for r in csv.DictReader(f)]
    require(bool(ids) and len(ids)==len(set(ids)),'Invalid sample list')
    by={}
    for p in dirs:
        v=json.loads((p/'read_accounting.json').read_text()); s=v['sample']
        require(s not in by and p.name==s and v['status']=='passed','Invalid sample result')
        by[s]=(p,v)
    require(set(by)==set(ids),'Missing or extra sample results')
    dest.mkdir()
    with (dest/'read_accounting.tsv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=FIELDS,delimiter='\t'); w.writeheader()
        for s in ids:
            _,v=by[s]; h=v['host_screen']; t=v['repeat_screen']; c=t['retained']; r=h['removed']
            require(v['raw_reads']==v['quality_removed']+v['contamination_removed']+v['repeat_removed']+v['clean_reads'],'Read accounting mismatch')
            require(sum(c.values())==v['clean_reads'],'Clean stream count mismatch')
            if v['layout']=='PE': require(c['R1']==c['R2'],'Pair count mismatch')
            w.writerow({**{k:v[k] for k in ('sample','layout','raw_reads','quality_removed','human_direct_hits','phix_direct_hits','contamination_removed','repeat_removed','clean_reads','clean_bases','retention_percent','direct_human_percent_of_raw','mean_clean_length')},
                'fastp_retained':sum(v['after_fastp'].values()),'human_pair_or_single_removed':r.get('human',0),'phix_pair_or_single_removed':r.get('phix',0),
                'mixed_human_phix_pair_removed':r.get('mixed_human_phix_pair',0),'unmapped_partner_removed':h['partner_removed'],
                'repeat_direct_hits':t['direct'].get('1',0),'repeat_partner_removed':t['partner_removed'],'clean_pairs':c['R1'] if v['layout']=='PE' else 0,
                'clean_quality_orphan1':c.get('orphan1',0),'clean_quality_orphan2':c.get('orphan2',0),'clean_single_reads':c['R1'] if v['layout']=='SE' else 0,
                'host_seconds':v['seconds']['host'],'trf_seconds':v['seconds']['trf'],'total_seconds':v['seconds']['total'],'warnings':';'.join(v['warnings'])})
    config=dest/'multiqc_config.yaml'; config.write_text('no_version_check: true\n' + ('fastp:\n  s_name_filenames: true\nfn_clean_sample_names: false\n' if report_inputs is not None else ''))
    inputs = report_inputs if report_inputs is not None else [by[s][0]/'reports' for s in ids]
    with (dest/'multiqc.log').open('w') as f:
        subprocess.run(['multiqc','--config',str(config),'--module','fastqc','--module','fastp','--outdir',str(dest),*[str(p) for p in inputs]],stdout=f,stderr=subprocess.STDOUT,check=True)
    require((dest/'multiqc_report.html').is_file() and (dest/'multiqc_report.html').stat().st_size>0,'MultiQC report missing')
    # MultiQC v1.27 writes per-module tabular exports; fail if a requested module is missing.
    for module in ('fastqc','fastp'):
        require((dest/'multiqc_data'/f'multiqc_{module}.txt').is_file(),f'MultiQC did not export {module}')
    (dest/'validation.json').write_text(json.dumps({'status':'passed','samples':ids,'sample_count':len(ids),'warnings':{s:by[s][1]['warnings'] for s in ids}},indent=2)+'\n')
    (dest/'README.txt').write_text('All counts are individual reads except clean_pairs. Host/PhiX labels reflect one reported primary hit per independently screened read, not exhaustive mapping. Contamination removal categories are disjoint and include discarded mates; mixed human/PhiX pairs are separate. Direct human percent uses raw individual reads as denominator and is not the host fraction before trimming. TRF follows contamination screening; pairs with either repeat-positive mate are discarded together. Quality orphans are screened independently. Warnings do not exclude samples. Raw QC reports may contain short overrepresented sequences: retain in access-controlled storage. No contaminated FASTQs or SAM are published. A killed task may leave private pre-depletion scratch; clean it according to local data policy.\n')
    print('PREPROCESSING_TABLES_PASSED')


def main():
    p=argparse.ArgumentParser(); p.add_argument('--sheet',type=Path,required=True); p.add_argument('--output',type=Path,required=True); p.add_argument('dirs',nargs='+',type=Path); a=p.parse_args()
    summarize(a.sheet,a.dirs,a.output)

if __name__=='__main__': main()
