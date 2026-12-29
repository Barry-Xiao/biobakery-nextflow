#!/usr/bin/env python3
"""008B: bounded-memory, deterministic handoff of clean reads to profiling.
Original clean files are retained. Only the temporary profiling copy gets
unique whitespace-free stream/ordinal identifiers (both tools read single ends).
"""
import argparse
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import tempfile

from preprocess_reads import records, require, write_record

FIELDS = ['sample', 'assay', 'read_1', 'read_2']
STREAMS = ('R1', 'R2', 'orphan1', 'orphan2')


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def load(path):
    return json.loads(path.read_text())


def sample_rows(run):
    with (run/'samplesheet.csv').open(newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        require(reader.fieldnames == FIELDS, 'Invalid original sheet')
        rows = list(reader)
    ids = [r['sample'] for r in rows]
    require(0 < len(ids) <= 3 and len(ids) == len(set(ids)), 'Invalid integrated pilot sample count')
    require(all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', s) and s not in ('summary','reports') for s in ids), 'Invalid sample ID')
    require(all(r['assay']=='mgx' for r in rows), 'Invalid assay')
    return rows


def accounting(folder, sample, paired):
    v = load(folder/'read_accounting.json')
    keys = STREAMS if paired else STREAMS[:1]
    require(v['status']=='passed' and v['sample']==sample and v['layout']==('PE' if paired else 'SE'), 'QC identity/layout mismatch')
    counts = v['repeat_screen']['retained']
    require(set(counts)==set(v['clean_files'])==set(keys), 'Missing or extra clean streams')
    require(all(type(n) is int and n>=0 for n in counts.values()), 'Invalid clean stream counts')
    require(not paired or counts['R1']==counts['R2'], 'Unequal clean mate counts')
    require(sum(counts.values())==v['clean_reads'] and v['clean_reads']>0, 'No clean reads or count mismatch; profiling stopped')
    require(v['raw_reads']==v['quality_removed']+v['contamination_removed']+v['repeat_removed']+v['clean_reads'], 'QC accounting mismatch')
    expected = {k:f'clean/{sample}_{k}.fastq.gz' for k in keys}
    require(v['clean_files']==expected, 'Unexpected clean FASTQ paths')
    paths = {k:folder/p for k,p in expected.items()}
    require(all(p.is_file() and not p.is_symlink() for p in paths.values()), 'Missing or linked clean FASTQ')
    require(len({(p.stat().st_dev,p.stat().st_ino) for p in paths.values()})==len(keys), 'Clean FASTQ reused')
    return v, paths, counts


def stage(folder, root, sample, paired):
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', sample) is not None, 'Invalid sample ID')
    require(root.is_dir() and not (root/sample).exists(), 'Handoff root missing or sample already exists')
    v, paths, counts = accounting(folder,sample,paired)
    with tempfile.TemporaryDirectory(prefix='.handoff-',dir=root) as d:
        temp = Path(d)/'ready'; temp.mkdir()
        output = temp/f'{sample}.profiling.fastq.gz'
        streams = {}; bases = 0
        with gzip.open(output,'wb',compresslevel=1) as out:
            for key,p in paths.items():
                n = 0; before = sha(p)
                for n,(_,seq,_,qual) in enumerate(records(p),1):
                    # This avoids QNAME collisions between mates and libraries.
                    # Original header is recoverable from the source stream + ordinal.
                    write_record(out,(f'@bb_{key}_{n}'.encode(),seq,b'+',qual))
                    bases += len(seq)
                require(n==counts[key], f'{sample}: {key} count mismatch')
                streams[key] = {'reads':n,'source_sha256':before,'source':v['clean_files'][key]}
        require(bases==v['clean_bases'], 'Clean base count mismatch')
        report = {'status':'passed','sample':sample,'layout':v['layout'],'reads':sum(counts.values()),'bases':bases,
                  'streams':streams,'stream_order':list(paths),'input_sha256':sha(output),'input_bytes':output.stat().st_size,
                  'accounting_sha256':sha(folder/'read_accounting.json'), 'identifier_scheme':'bb_<stream>_<1-based ordinal>'}
        (temp/'handoff.json').write_text(json.dumps(report,indent=2)+'\n')
        temp.rename(root/sample)
    print('PROFILE_HANDOFF_SAMPLE_PASSED',sample,report['reads'])


def handoff(run, row):
    s=row['sample']; folder=run/'results/preprocessing/per_sample'/s
    v, paths, counts=accounting(folder,s,bool(row['read_2']))
    d=run/'profiling-inputs'/s; r=load(d/'handoff.json'); inp=d/f'{s}.profiling.fastq.gz'
    require(r['status']=='passed' and r['sample']==s and r['layout']==v['layout'] and r['reads']==v['clean_reads'] and r['bases']==v['clean_bases'], 'Handoff accounting mismatch')
    require(r['accounting_sha256']==sha(folder/'read_accounting.json'), 'Published QC accounting changed')
    require(r['stream_order']==list(paths) and set(r['streams'])==set(paths), 'Handoff stream set/order mismatch')
    require(all(r['streams'][k]['reads']==counts[k] and r['streams'][k]['source']==v['clean_files'][k] for k in paths), 'Handoff stream count/path mismatch')
    require(inp.is_file() and not inp.is_symlink() and inp.stat().st_size==r['input_bytes'], 'Missing/changed profiling input')
    return r,inp,paths


def sheet(run, pending_rows=None):
    # Execution-test caller supplies verified pending rows only. It deliberately
    # skips cohort aggregation; handoff() still verifies every sample's QC.
    if pending_rows is None:
        rows=sample_rows(run)
        validation=load(run/'results/preprocessing/summary/validation.json')
        require(validation['status']=='passed' and validation['samples']==[r['sample'] for r in rows], 'QC cohort validation mismatch')
    else:
        rows=pending_rows
        require(rows and len({r['sample'] for r in rows})==len(rows), 'Invalid pending rows')
    require({p.name for p in (run/'profiling-inputs').iterdir()}=={r['sample'] for r in rows}, 'Missing/extra handoff directory')
    output=[]
    for row in rows:
        r,inp,_=handoff(run,row)
        output.append({'sample':row['sample'],'assay':'mgx','read_1':str(inp),'read_2':''})
    with (run/'profiling-samplesheet.csv').open('x',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=FIELDS); writer.writeheader(); writer.writerows(output)
    print('PROFILE_HANDOFF_SHEET_PASSED',len(output))


def profiling_args(command, tool):
    """Extract the exact primary input command; shared with sample completion."""
    command = command.replace('\\\n', ' ')
    lines = [shlex.split(line) for line in command.splitlines() if line.strip().startswith(tool+' ')]
    if tool == 'metaphlan':
        lines = [a for a in lines if '--input_type' in a and a[a.index('--input_type')+1]=='fastq']
    require(len(lines)==1, f'Expected one {tool} input command')
    return lines[0]


def task_inputs(run, rows):
    """Inspect exact completed task commands, not guessed filenames."""
    result={r['sample']:{} for r in rows}
    patterns={'metaphlan':r'MGX:TAXONOMIC_PROFILING:metaphlan \(([^:]+):[^)]+\)',
              'humann':r'MGX:FUNCTIONAL_PROFILING:humann \(([^)]+)\)'}
    with (run/'analysis/reports/trace.tsv').open(newline='') as f:
        for row in csv.DictReader(f,delimiter='\t'):
            for tool,pattern in patterns.items():
                match=re.fullmatch(pattern,row['name'])
                if not match: continue
                s=match[1]; h=row['hash']
                require(s in result and tool not in result[s] and row['status']=='COMPLETED' and row['exit']=='0','Unexpected profiling task')
                require(re.fullmatch(r'[a-f0-9]{2}/[a-f0-9]+',h) is not None,'Invalid task hash')
                paths=list((run/'analysis/work').glob(h+'*'))
                require(len(paths)==1 and paths[0].is_dir(),'Missing or ambiguous task directory')
                args=profiling_args((paths[0]/'.command.sh').read_text(),tool)
                arg=args[1] if tool=='metaphlan' else args[args.index('--input')+1]
                result[s][tool]=paths[0]/arg
    require(all(set(v)==set(patterns) for v in result.values()),'Missing profiling tasks')
    return result


def verify(run):
    """Compute-node verification before functional tables are released."""
    rows=sample_rows(run); inputs=task_inputs(run,rows)
    tax=load(run/'results/taxonomy_metaphlan_4.1.1/validation.json')
    require(tax['status']=='passed' and tax['sample_order']==[r['sample'] for r in rows],'Taxonomy cohort mismatch')
    with (run/'profiling-samplesheet.csv').open(newline='') as f:
        derived=list(csv.DictReader(f))
    expected=[]; result={}
    for row in rows:
        s=row['sample']; r,inp,paths=handoff(run,row)
        expected.append({'sample':s,'assay':'mgx','read_1':str(inp),'read_2':''})
        require(sha(inp)==r['input_sha256'], f'{s}: combined FASTQ changed')
        require(all(sha(p)==r['streams'][k]['source_sha256'] for k,p in paths.items()),f'{s}: published clean FASTQ changed')
        require(all(p.is_file() and p.samefile(inp) for p in inputs[s].values()),f'{s}: profiling tasks did not use the same verified input')
        require(tax['samples'][s]['reads_processed']==r['reads'],f'{s}: MetaPhlAn input read count mismatch')
        result[s]={**r,'metaphlan_reads_processed':tax['samples'][s]['reads_processed'], 'humann_input_identity_verified':True,
                   'task_inputs':{k:str(v) for k,v in inputs[s].items()}}
    require(derived==expected,'Derived profiling sheet changed')
    return {'status':'passed','samples':result,'sample_order':[r['sample'] for r in rows],
            'note':'HUMAnN input identity verified from completed task command and staged file; not an independent HUMAnN processed-read counter.'}


def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='action',required=True)
    s=sub.add_parser('stage'); s.add_argument('--folder',type=Path,required=True); s.add_argument('--root',type=Path,required=True); s.add_argument('--sample',required=True); s.add_argument('--paired',action='store_true')
    s=sub.add_parser('sheet'); s.add_argument('--run',type=Path,required=True)
    a=p.parse_args()
    if a.action=='stage': stage(a.folder,a.root,a.sample,a.paired)
    else: sheet(a.run)

if __name__=='__main__':
    os.umask(0o077)
    main()
