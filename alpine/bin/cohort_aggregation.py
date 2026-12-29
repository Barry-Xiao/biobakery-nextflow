#!/usr/bin/env python3
"""009C-3: aggregate the exact certified cohort; never use historical work files.

Host prepare/publish run under the existing controller lock and live checks.
QC and functional tasks run inside the pinned images using the staged plan.
No raw writes, cleanup, in-place historical upgrades or production release.
"""
import argparse
import csv
import math
import os
from pathlib import Path
import subprocess
import sys

import analysis_execution as ex
import database_manager as db
import functional_tables as ft
import launcher_preflight as lp
import preprocessing_report as qc
import sample_completion as sc
import sample_identity as si
import sample_import as imp
import taxonomy_replay as tax

STAGE = 'cohort-staging'
PLAN = 'aggregation-plan.json'
FINAL = Path('results/cohort')
READY = 'COHORT_COMPLETE'
MANIFEST = 'cohort-manifest.json'
TAX = 'taxonomy_metaphlan_4.1.1'
FUNC = 'functional_humann_3.9'
QC = 'summary'
require = si.require


def sample_summary(run):
    summary = sc.json_file(run, ex.SUMMARY)
    si.keys(summary, ('schema_version','status','cohort_aggregation','sample_order','reused','processed','certificates','execution_sha256'), 'Sample execution summary')
    ids = ft.samples(sc.path_in(run, 'samplesheet.csv'))
    require(summary['schema_version'] == 1 and summary['status'] == 'samples_certified' and
            summary['cohort_aggregation'] == 'not_run' and summary['sample_order'] == ids,
            'Expected exact certified sample summary')
    require(len(summary['reused']) + len(summary['processed']) == len(ids) and
            not set(summary['reused']) & set(summary['processed']) and
            set(summary['reused']) | set(summary['processed']) == set(ids) and
            set(summary['certificates']) == set(ids), 'Invalid certified sample partition')
    require({p.name for p in sc.path_in(run, sc.ROOT, directory=True).iterdir()} == set(ids), 'Missing or extra sample certificates')
    return summary


def certificates(run, summary, *, full=False):
    result = {}
    for s in summary['sample_order']:
        relative = Path(sc.ROOT)/s/sc.MANIFEST
        m, digest = db.read_json(sc.path_in(run, relative))
        sc.validate_manifest(m, s)
        marker = sc.json_file(run, Path(sc.ROOT)/s/sc.READY)
        require(marker == {'schema_version':sc.SCHEMA,'sample':s,'manifest_sha256':digest} and
                digest == summary['certificates'][s], f'Certificate mismatch: {s}')
        if full:
            require(sc.verify(run, s) == m, f'Certificate changed: {s}')
        result[s] = m
    return result


def verified(run, here, env):
    # Only current fresh run (ar.verify within ex.live/load checks revision).
    ex.live(run, here, env)
    data, pending, roots = ex.load(run, here)
    summary = sample_summary(run)
    require(summary['execution_sha256'] == data['execution_sha256'] and
            summary['reused'] == data['reuse_plan']['reused'] and
            summary['processed'] == [r['sample'] for r in pending], 'Summary disagrees with execution plan')
    certs = certificates(run, summary, full=True)
    for s,m in certs.items():
        require(si.compatible(m['input'], data['inputs'][s], m['processing'], data['snapshot']['processing']), f'Incompatible certificate: {s}')
        roots |= imp.historical_roots(run, s, m)
        si.check_metadata(data['inputs'][s])
    imp.protect([run], roots)
    return summary, certs, roots


def plan_for(run, summary):
    return {'schema_version':1, 'sample_summary_sha256':db.hash_file(sc.path_in(run, ex.SUMMARY)),
            'samplesheet_sha256':db.hash_file(sc.path_in(run, 'samplesheet.csv')),
            'sample_order':summary['sample_order'], 'certificates':summary['certificates']}


def prepare(run, here, env):
    summary, certs, roots = verified(run, here, env)
    # No writes if any final/staged destination exists or is a link.
    imp.destination(run, FINAL, protected=roots)
    stage = imp.destination(run, STAGE, protected=roots)
    stage.mkdir(mode=0o700)
    ex.exclusive_json(run, str(Path(STAGE)/PLAN), plan_for(run, summary))
    tax.merge(run, certified_ids=summary['sample_order'], output=stage/TAX)


def task_inputs(run):
    """No historical paths, Git executable, or raw FASTQ reads inside containers."""
    summary = sample_summary(run)
    require(sc.json_file(run, Path(STAGE)/PLAN) == plan_for(run, summary), 'Aggregation plan changed')
    return summary, certificates(run, summary)


def selected_files(run, certs, predicate):
    selected = []
    for s,m in certs.items():
        for relative, record in m['files'].items():
            if predicate(s, relative):
                path = sc.path_in(run, relative)
                require(sc.file_record(path) == record, f'Aggregation input changed: {relative}')
                selected.append(path)
    return selected


def qc_inputs(run, certs):
    return selected_files(run, certs, lambda s,p: p.startswith(str(sc.qc_path(s))+'/reports/') and
                          (p.endswith('_fastp.json') or p.endswith('_fastqc.zip')))


def validate_multiqc(folder, inputs):
    """MultiQC 1.27's source ledger and module TSVs must cover every report.

    Names may be FastQC internal filenames, not sample IDs. Match source files
    explicitly, and reject any name collision or dropped report.
    """
    expected = {'fastp':set(), 'fastqc':set()}
    for p in inputs:
        module = 'fastp' if p.name.endswith('_fastp.json') else 'fastqc'
        require(p.name not in expected[module], 'Duplicate QC report basename')
        expected[module].add(p.name)
    observed = {m:{} for m in expected}
    with sc.path_in(folder,'multiqc_data/multiqc_sources.txt').open(newline='') as f:
        reader = csv.DictReader(f, delimiter='\t')
        require(reader.fieldnames == ['Module','Section','Sample Name','Source'], 'Unexpected MultiQC source ledger')
        for row in reader:
            mod = row['Module'].lower()
            name = row['Sample Name']; source = Path(row['Source']).name
            require(mod in expected and name and name not in observed[mod], 'Unexpected or duplicate MultiQC sample')
            observed[mod][name] = source
    for mod, names in observed.items():
        require(len(names) == len(expected[mod]) and set(names.values()) == expected[mod], f'MultiQC {mod} sources incomplete or duplicated')
        with sc.path_in(folder,f'multiqc_data/multiqc_{mod}.txt').open(newline='') as f:
            reader = csv.reader(f, delimiter='\t'); header = next(reader, [])
            require(header and header[0] == 'Sample', f'Invalid MultiQC {mod} header')
            ids = [row[0] for row in reader if row]
            require(len(ids) == len(set(ids)) and set(ids) == set(names), f'MultiQC {mod} data coverage mismatch')
    return observed


def qc_task(run):
    summary, certs = task_inputs(run)
    selected_files(run, certs, lambda s,p: p == str(sc.qc_path(s)/'read_accounting.json'))
    inputs = qc_inputs(run, certs)
    qc.summarize(run/'samplesheet.csv', [run/sc.qc_path(s) for s in summary['sample_order']], Path(QC), report_inputs=inputs)
    validate_multiqc(Path(QC), inputs)


def locked_mapping_hashes(run, utility):
    """Check actual mapping inputs against the sealed component receipt."""
    manifest = sc.json_file(run, 'provenance/database-manifest.json')
    receipt, digest = db.read_json(utility.parent/db.RECEIPT)
    require(digest == manifest['components']['utility_mapping'], 'Utility mapping receipt changed')
    hashes = {}
    for name in ('map_ko_uniref90.txt.gz','map_level4ec_uniref90.txt.gz'):
        record = receipt['files']['data/'+name]
        actual = sc.file_record(utility/name)
        require(actual == {'size_bytes':record['size'],'sha256':record['sha256']}, f'Locked utility mapping changed: {name}')
        hashes[name] = actual['sha256']
    return hashes


def functional_task(run, utility):
    _, certs = task_inputs(run)
    selected_files(run, certs, lambda s,p: p in set(map(str,sc.native_paths(s).values())) or p == str(Path(sc.ROOT)/s/sc.LOG))
    hashes = locked_mapping_hashes(run, utility)
    ft.build(run, utility, Path(FUNC), certified=certs)
    require(sc.json_file(Path(FUNC),'validation.json')['utility_mapping_sha256']==hashes and
            locked_mapping_hashes(run,utility)==hashes,'Utility mapping changed during aggregation')


def matrix(path, ids, first, *, na=False):
    # Streaming validation: exact ordered columns, sorted unique features,
    # finite nonnegative abundances; native unavailable values only for taxonomy.
    with path.open(newline='') as f:
        reader = csv.reader(f, delimiter='\t')
        require(next(reader, []) == [first,*ids], f'Wrong cohort columns: {path}')
        previous = None
        for row in reader:
            require(len(row)==len(ids)+1 and row[0] and (previous is None or row[0]>previous), f'Invalid feature row: {path}')
            previous = row[0]
            for value in row[1:]:
                if na and value=='NA': continue
                n = float(value)
                require(math.isfinite(n) and n>=0, f'Invalid value: {path}')
                if path.name=='pathcoverage.native.tsv': require(n<=1, f'Invalid pathway coverage: {path}')
        if first=='feature' or path.parent.name=='all_taxa' or path.name=='humann_compatible_relative_abundance.tsv':
            require(previous is not None, f'Empty cohort matrix: {path}')


def validate_outputs(stage, run, summary, certs):
    ids = summary['sample_order']
    qp = sc.path_in(stage, QC, directory=True)
    tp = sc.path_in(stage, TAX, directory=True)
    fp = sc.path_in(stage, FUNC, directory=True)
    q = sc.json_file(qp,'validation.json')
    require(q['status']=='passed' and q['samples']==ids and q['sample_count']==len(ids) and
            q['warnings']=={s:certs[s]['evidence']['warnings'] for s in ids}, 'QC cohort inventory mismatch')
    with sc.path_in(qp,'read_accounting.tsv').open(newline='') as f:
        reader=csv.DictReader(f,delimiter='\t'); require(reader.fieldnames==qc.FIELDS, 'Invalid QC summary columns')
        rows=list(reader)
    require([r['sample'] for r in rows]==ids, 'Wrong QC sample order')
    for r in rows:
        s=r['sample']; a=sc.json_file(run,sc.qc_path(s)/'read_accounting.json')
        for k in ('raw_reads','clean_reads','clean_bases','quality_removed','contamination_removed','repeat_removed'):
            require(int(r[k])==a[k], f'QC accounting mismatch: {s} {k}')
        require(r['layout']==certs[s]['input']['layout'], 'QC layout mismatch')
    require(sc.path_in(qp,'multiqc_report.html').stat().st_size>0, 'Missing MultiQC report')
    validate_multiqc(qp, qc_inputs(run,certs))
    t=sc.json_file(tp,'validation.json')
    require(t['status']=='passed' and t['sample_order']==ids and t['index']==tax.INDEX and
            t['samples']=={s:certs[s]['evidence']['taxonomy_replay'] for s in ids}, 'Taxonomy cohort inventory mismatch')
    paths=[f'all_taxa/{m}.tsv' for m in ('relative_abundance','estimated_read_counts','coverage')]
    paths += [f'bacteria_only/{rank}/{m}.tsv' for rank in tax.RANKS.values() for m in ('relative_abundance','estimated_read_counts','coverage','relative_abundance_renorm')]
    paths += ['humann_compatible_relative_abundance.tsv']
    for p in paths: matrix(sc.path_in(tp,p),ids,'clade_name',na=True)
    sc.path_in(tp,'taxids.tsv'); sc.path_in(tp,'README.txt')
    f=sc.json_file(fp,'validation.json')
    require(f['status']=='passed' and f['sample_order']==ids and f['humann']=='3.9' and f['limitation']==ft.WARNING and set(f['samples'])==set(ids), 'Functional cohort inventory mismatch')
    for s in ids:
        require(f['samples'][s]['native_sha256']=={k:certs[s]['files'][str(p)]['sha256'] for k,p in sc.native_paths(s).items()}, f'Functional source mismatch: {s}')
        require(f['samples'][s]['effective_settings']==certs[s]['evidence']['humann_effective_settings'], f'Functional settings mismatch: {s}')
        require(sc.file_record(sc.path_in(fp,f'logs/{s}/humann-effective.log'))==certs[s]['files'][str(Path(sc.ROOT)/s/sc.LOG)], 'Copied effective log mismatch')
        require(sc.path_in(fp,f'logs/{s}/command.sh').read_text()==certs[s]['evidence']['humann']['command'], 'Copied command mismatch')
    names=[f'{feature}.{unit}.tsv' for feature in ft.ABUNDANCE for unit in ('native','cpm')]+['pathcoverage.native.tsv']
    require(set(f['merged_files'])==set(names), 'Functional merged inventory mismatch')
    for name in names:
        path=sc.path_in(fp,'merged/'+name); require(db.hash_file(path)==f['merged_files'][name], 'Functional merged checksum mismatch')
        matrix(path,ids,'feature')
    sc.path_in(fp,'KNOWN_LIMITATIONS.txt')


def inventory(root):
    # Walk only real directories and independent regular files, never follow links.
    files={}
    def walk(folder):
        db.directory(folder)
        for p in sorted(folder.iterdir()):
            if p.is_symlink(): raise ValueError(f'Linked cohort output: {p}')
            if p.is_dir(): walk(p)
            else: files[str(p.relative_to(root))]=sc.file_record(p)
    walk(root)
    return files


def publish(run, here, env):
    summary, certs, roots = verified(run, here, env)
    stage = sc.path_in(run, STAGE, directory=True)
    dest = imp.destination(run, FINAL, protected=roots)
    require({p.name for p in stage.iterdir()}=={PLAN,QC,TAX,FUNC}, 'Unexpected cohort staging content')
    require(sc.json_file(stage, PLAN)==plan_for(run,summary), 'Aggregation plan changed')
    validate_outputs(stage,run,summary,certs)
    files=inventory(stage)
    tasks={}
    for phase, process, folder in (('cohort-qc','PREPROCESS_REPORT',QC),
                                   ('cohort-functional','FUNCTIONAL_TABLES',FUNC)):
        work,evidence=sc.task(run,phase,process)
        # Ensure Nextflow actually completed each task and its publication
        # contains precisely the same regular output bytes as the task.
        expected={p[len(folder)+1:]:v for p,v in files.items() if p.startswith(folder+'/')}
        require(inventory(sc.path_in(run,(work/folder).relative_to(run),directory=True))==expected,
                f'Published cohort outputs differ from task: {phase}')
        tasks[phase]=evidence
    ex.exclusive_json(run, str(Path(STAGE)/MANIFEST), {'schema_version':1,'status':'complete','sample_order':summary['sample_order'],
        'certificates':summary['certificates'],'reused':summary['reused'],'processed':summary['processed'],
        'cohort_aggregation':'passed','sample_summary_sha256':db.hash_file(run/ex.SUMMARY),
        'run_identity_sha256':db.hash_file(run/'run-identity.json'),'limitation':ft.WARNING,'tasks':tasks,'files':files})
    ex.exclusive_json(run,str(Path(STAGE)/READY),{'schema_version':1,'manifest_sha256':db.hash_file(stage/MANIFEST)})
    # Controller holds exclusive lock; no existing destination may be replaced.
    require(not os.path.lexists(dest), 'Cohort destination already exists')
    stage.rename(dest); db.sync_dir(dest.parent); db.sync_dir(run)


def verify_final(run):
    final=sc.path_in(run,FINAL,directory=True)
    manifest,digest=db.read_json(sc.path_in(final,MANIFEST))
    require(sc.json_file(final,READY)=={'schema_version':1,'manifest_sha256':digest}, 'Cohort marker mismatch')
    require(manifest['schema_version']==1 and manifest['status']=='complete' and manifest['cohort_aggregation']=='passed','Invalid cohort manifest')
    summary=sample_summary(run)
    require(manifest['sample_order']==summary['sample_order'] and manifest['certificates']==summary['certificates'] and
            manifest['reused']==summary['reused'] and manifest['processed']==summary['processed'] and
            manifest['sample_summary_sha256']==db.hash_file(sc.path_in(run,ex.SUMMARY)) and
            manifest['run_identity_sha256']==db.hash_file(sc.path_in(run,'run-identity.json')), 'Cohort source identity mismatch')
    files=inventory(final); files.pop(MANIFEST); files.pop(READY)
    require(files==manifest['files'], 'Cohort file inventory or integrity mismatch')
    certificates(run,summary,full=True)
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('prepare','qc','functional','publish','verify'))
    parser.add_argument('--run',required=True); parser.add_argument('--alpine-dir'); parser.add_argument('--utility-dir',type=Path)
    args=parser.parse_args()
    try:
        run=lp.safe_path(args.run,'Run')
        if args.action in ('prepare','publish'):
            here=lp.safe_path(args.alpine_dir,'Alpine directory')
            with imp.lock(run,True,inherited_fd=9):
                (prepare if args.action=='prepare' else publish)(run,here,os.environ)
        elif args.action in ('qc','functional'):
            phase='cohort-qc' if args.action=='qc' else 'cohort-functional'
            require(Path.cwd().resolve().is_relative_to((run/phase/'work').resolve()), 'Must execute in isolated cohort task directory')
            if args.action=='qc': qc_task(run)
            else:
                require(args.utility_dir is not None,'Utility mapping required')
                functional_task(run,args.utility_dir)
        else:
            with imp.lock(run,False): verify_final(run)
            print('COHORT_INTEGRITY_PASSED')
    except (OSError,ValueError,KeyError,TypeError,lp.PreflightError,db.DatabaseError,subprocess.CalledProcessError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr); return 2
    return 0


if __name__=='__main__':
    os.umask(0o077)
    sys.exit(main())
