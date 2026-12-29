#!/usr/bin/env python3
"""009B-2: certify one native sample result, independent of cohort aggregation.

Caller must collect identities BEFORE processing, hold the run lock, perform
existing live preflights, and call on a compute node after tasks and publication
finish. 009C-2 integrates the explicit analysis-test mode; production is gated.
"""
import csv
import os
from pathlib import Path
import re
import shlex
import shutil
from types import SimpleNamespace

import analysis_run as ar
import database_manager as db
import functional_tables as ft
import profile_handoff as handoff
import sample_identity as si
import taxonomy_replay as tax

SCHEMA = 2
ROOT = 'sample_manifests'
MANIFEST = 'result-manifest.json'
READY = 'SAMPLE_COMPLETE'
LOG = 'humann-effective.log'

require = si.require


def path_in(run, relative, directory=False):
    """Reject links below the logical run root; preserve Alpine alias above it."""
    parts = db.relative(str(relative)).parts
    db.directory(run)
    path = run
    for part in parts[:-1]:
        path = path/part
        db.directory(path)
    path = path/parts[-1]
    (db.directory if directory else db.regular)(path)
    return path


def signature(path):
    st = db.regular(path)
    return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)


def file_record(path):
    before = signature(path)
    digest = db.hash_file(path)
    after = signature(path)
    require(before==after, f'Output changed during inventory: {path}')
    return {'size_bytes': after[2], 'sha256': digest}


def json_file(run, relative):
    return db.read_json(path_in(run,relative))[0]


def qc_path(sample):
    return Path('results/preprocessing/per_sample')/sample


def tax_paths(sample):
    stem = f'{sample}_{tax.INDEX}'
    base = Path('results/metaphlan')/tax.INDEX
    return {k:base/(stem+suffix) for k,suffix in (
        ('humann','_profile.tsv'),('research','_research.tsv'),
        ('report','_research.json'),('mapping','_bowtie2.tsv'))}


def native_paths(sample):
    base = Path('results/humann/humann_v37/main')
    return {f:base/f'{sample}_{f}_humann_v37.tsv' for f in ft.NATIVE}


def expected_paths(sample, layout, counts):
    """Permanent native outputs only. No cohort tables, combined FASTQ or SAM."""
    si.sample_id(sample)
    require(layout in ('PE','SE'), 'Invalid library layout')
    roles = handoff.STREAMS if layout == 'PE' else handoff.STREAMS[:1]
    si.keys(counts, roles, 'Clean counts')
    require(all(type(n) is int and n >= 0 for n in counts.values()) and sum(counts.values()) > 0,
            'Invalid clean counts')
    qc = qc_path(sample)
    paths = [qc/'read_accounting.json', *[qc/'clean'/f'{sample}_{r}.fastq.gz' for r in roles]]
    reports = qc/'reports'
    paths.extend(reports/f for f in ('commands.txt','fastp.log','bowtie2.log',
                                    f'{sample}_fastp.json',f'{sample}_fastp.html'))
    for stage, selected in (('raw', roles[:2] if layout == 'PE' else roles),
                            ('clean', [r for r in roles if counts[r]])):
        folder = reports/f'fastqc_{stage}'
        paths.append(folder/'fastqc.log')
        for role in selected:
            paths.extend(folder/f'{sample}_{stage}_{role}_fastqc.{ext}' for ext in ('html','zip'))
    paths.extend(tax_paths(sample).values())
    paths.extend(native_paths(sample).values())
    paths.append(Path(ROOT)/sample/LOG)
    return {str(p) for p in paths}


def task(run, phase, name):
    """Find exactly one successful task for this sample; ignore other samples."""
    trace = path_in(run, f'{phase}/reports/trace.tsv')
    with trace.open(newline='') as f:
        rows = [r for r in csv.DictReader(f,delimiter='\t') if r['name'] == name]
    require(len(rows)==1 and rows[0]['status']=='COMPLETED' and rows[0]['exit']=='0',
            f'Missing, failed or ambiguous completed task: {name}')
    row = rows[0]; h = row['hash']
    require(re.fullmatch(r'[a-f0-9]{2}/[a-f0-9]+',h), 'Invalid task hash')
    paths = list((run/phase/'work').glob(h+'*'))
    require(len(paths)==1, f'Missing/ambiguous work directory: {name}')
    folder = path_in(run, paths[0].relative_to(run), directory=True)
    command_path = folder/'.command.sh'
    db.regular(command_path)
    command = command_path.read_text()
    require(bool(command.strip()), 'Empty task command')
    return folder, {'trace':row, 'command':command, 'work_directory':str(folder.relative_to(run))}


def option(args, key):
    require(args.count(key)==1 and args.index(key)+1<len(args), f'Missing/repeated {key}')
    return args[args.index(key)+1]


def original_row(run, record):
    with path_in(run,'samplesheet.csv').open(newline='',encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        require(reader.fieldnames==list(si.FIELDS), 'Invalid original sheet')
        rows = [r for r in reader if r['sample']==record['sample']]
    expected = {'sample':record['sample'],'assay':record['assay'],
                'read_1':record['files']['R1']['path'],
                'read_2':record['files'].get('R2',{}).get('path','')}
    require(rows==[expected], 'Original sample sheet/input identity mismatch')
    return expected


def capture(run, record, processing):
    """Read and validate the actual outputs and task evidence for one sample."""
    si.validate_input(record); si.validate_processing(processing)
    sample = record['sample']; layout = record['layout']; row = original_row(run,record)
    qc = qc_path(sample)
    path_in(run,qc,directory=True)
    account, clean, counts = handoff.accounting(run/qc,sample,layout=='PE')
    paths = expected_paths(sample,layout,counts)
    log_path = str(Path(ROOT)/sample/LOG)
    signatures = {p:signature(path_in(run,p)) for p in sorted(paths-{log_path})}
    files = {p:file_record(path_in(run,p)) for p in signatures}
    require(all(v['size_bytes']>0 for p,v in files.items() if not p.endswith('.log')),
            'Empty required native output')
    require(account['profile']==json_file(run,'preprocessing-pilot.json'), 'QC science profile mismatch')
    # Confirm per-sample QC work and published accounting are identical.
    qdir, qe = task(run,'preprocessing',f'PREPROCESS_SAMPLE ({sample})')
    for p in files:
        if p==str(qc/'read_accounting.json') or p.startswith(str(qc/'reports')+'/'):
            work_file=qdir/sample/Path(p).relative_to(qc)
            require(db.hash_file(work_file)==files[p]['sha256'], f'Published QC evidence differs from task output: {p}')
    lines = [shlex.split(line) for line in qe['command'].replace('\\\n',' ').splitlines()
             if line.strip().startswith('/opt/qc/bin/python ') and 'preprocess_reads.py' in line]
    require(len(lines)==1, 'Missing/ambiguous preprocessing command')
    args = lines[0]
    require(option(args,'--sample')==sample and option(args,'--read1')==row['read_1'] and
            option(args,'--profile')==str(run/'preprocessing-pilot.json'), 'QC input/profile mismatch')
    require((option(args,'--read2')==row['read_2']) if layout=='PE' else '--read2' not in args,
            'QC mate/layout mismatch')
    # Existing handoff checks stream order, counts and accounting. Verify bytes
    # against that task-generated report and both actual staged input paths.
    hrel = Path('profiling-inputs')/sample/'handoff.json'
    path_in(run,hrel)
    h, inp, _ = handoff.handoff(run,row)
    path_in(run,inp.relative_to(run))
    require(h['identifier_scheme']=='bb_<stream>_<1-based ordinal>', 'Unexpected handoff identifier scheme')
    require(db.hash_file(inp)==h['input_sha256'], 'Combined profiling FASTQ changed')
    require(all(files[str(p.relative_to(run))]['sha256']==h['streams'][k]['source_sha256']
                for k,p in clean.items()), 'Published clean FASTQ changed')
    mdir, me = task(run,'analysis',f'MGX:TAXONOMIC_PROFILING:metaphlan ({sample}:{tax.INDEX})')
    udir, ue = task(run,'analysis',f'MGX:FUNCTIONAL_PROFILING:humann ({sample})')
    ma = handoff.profiling_args(me['command'],'metaphlan')
    ua = handoff.profiling_args(ue['command'],'humann')
    for folder, arg in ((mdir,ma[1]),(udir,option(ua,'--input'))):
        staged = folder/arg
        require(staged.is_file() and staged.samefile(inp), 'Profiling task did not use the same verified input')
    # Reuse native dual-profile validator, without creating or rewriting its report.
    tp = tax_paths(sample)
    replay = json_file(run,tp['report'])
    verified = tax.validate(SimpleNamespace(sample=sample,index=tax.INDEX,
        mapping=run/tp['mapping'],humann=run/tp['humann'],research=run/tp['research'],
        primary_seconds=replay['primary_seconds'],replay_seconds=replay['replay_seconds']))
    require(replay==verified and replay['reads_processed']==h['reads'], 'Taxonomy replay report/count mismatch')
    for p in tp.values():
        require(db.hash_file(mdir/p.name)==files[str(p)]['sha256'],f'MetaPhlAn published output differs: {p}')
    staged_tax = udir/option(ua,'--taxonomic-profile')
    require(staged_tax.is_file() and handoff.sha(staged_tax)==files[str(tp['humann'])]['sha256'],
            'HUMAnN prescreen profile mismatch')
    require(option(ua,'--output-basename')==sample, 'HUMAnN sample mismatch')
    log = path_in(run,udir.relative_to(run)/LOG)
    settings = ft.verify_log(log)
    for feature,p in native_paths(sample).items():
        ft.table(run/p,sample,feature)
        require(db.hash_file(udir/p.name)==files[str(p)]['sha256'], f'HUMAnN published output differs: {p}')
    evidence = {'preprocessing':qe,'metaphlan':me,'humann':ue,'handoff':h,
                'taxonomy_replay':replay,'humann_effective_settings':settings,
                'clean_counts':counts,'warnings':account['warnings'],
                'limitation':ft.WARNING,'humann_input_identity_verified':True}
    return files,evidence,log,signatures


def protect_raw(run, record):
    """Refuse certificate writes if the run overlaps any original read directory.

    This is an additional defense, not a replacement for launcher-wide path
    and read-only mount preflights. Resolve only for safety comparison, never
    for construction of tool paths. No writes to, or cleanup of, raw reads.
    """
    si.validate_input(record)
    for item in record['files'].values():
        path = Path(item['path'])
        for parent in (path.parent, path.resolve(strict=True).parent):
            require(not ar.overlap(run, parent),
                    f'Run directory overlaps protected raw read directory: {parent}')


def publish(run, input_record, initial_snapshot, here):
    """Publish a new certificate; never overwrite even an incomplete certificate.

    initial_snapshot must be captured before biological processing by the
    trusted caller. Integrated-pilot and explicit analysis-test snapshots are
    supported; production execution and recovery remain gated.
    """
    run = si.lp.safe_path(str(run),'Run directory'); here = Path(here)
    sample = input_record['sample']; si.sample_id(sample)
    protect_raw(run, input_record)
    require(initial_snapshot['source_mode'] in ('integrated_pilot','analysis_test'), 'Only executed integrated pilot or analysis-test snapshots supported')
    require(si.processing_from_snapshot(run,here)==initial_snapshot, 'Processing snapshot changed')
    processing = initial_snapshot['processing']
    root = run/ROOT; dest = root/sample
    if os.path.lexists(root): db.directory(root)
    require(not os.path.lexists(dest), 'Sample certificate already exists; no overwrite')
    files,evidence,log,signatures = capture(run,input_record,processing)
    si.verify_unchanged(input_record)
    require(si.processing_from_snapshot(run,here)==initial_snapshot, 'Processing snapshot changed during completion')
    protect_raw(run, input_record)
    # The exclusive mkdir is the publication claim. A crash before the marker
    # leaves an incomplete directory, deliberately not automatically repaired.
    root.mkdir(mode=0o700,exist_ok=True); db.directory(root)
    db.sync_dir(run)
    dest.mkdir(mode=0o700)
    db.sync_dir(root)
    log_record = file_record(log)
    with log.open('rb') as src, (dest/LOG).open('xb') as out:
        shutil.copyfileobj(src,out); out.flush(); os.fsync(out.fileno())
    require(file_record(dest/LOG)==log_record and file_record(log)==log_record,
            'Effective HUMAnN log changed during publication')
    require(ft.verify_log(dest/LOG)==evidence['humann_effective_settings'], 'Effective log changed')
    relative_log=str(Path(ROOT)/sample/LOG)
    files[relative_log] = log_record
    signatures[relative_log]=signature(dest/LOG)
    manifest = {'schema_version':SCHEMA,'status':'complete','sample':sample,
                'source_run':run.name,'source_run_identity_sha256':db.hash_file(run/'run-identity.json'),
                'input':input_record,'processing':processing,'code_audit':initial_snapshot['code_audit'],
                'evidence':evidence,'files':files}
    db.atomic_json(dest/MANIFEST,manifest)
    # Full hashes were collected while the caller holds the run lock. Detect
    # observable drift during the subsequent input rehash and publication.
    validate_manifest(manifest,sample)
    for p,initial in signatures.items():
        require(signature(path_in(run,p))==initial, f'Output changed before completion marker: {p}')
    si.check_metadata(input_record)
    marker = {'schema_version':SCHEMA,'sample':sample,'manifest_sha256':db.hash_file(dest/MANIFEST)}
    db.atomic_json(dest/READY,marker)
    return marker


def validate_manifest(m,sample):
    si.keys(m,('schema_version','status','sample','source_run','source_run_identity_sha256',
               'input','processing','code_audit','evidence','files'),'Result manifest')
    require(type(m['schema_version']) is int and m['schema_version']==SCHEMA and
            m['status']=='complete' and m['sample']==sample, 'Invalid completion schema/sample')
    si.validate_input(m['input']); si.validate_processing(m['processing'])
    require(m['input']['sample']==sample,'Input/result sample mismatch')
    si.sha256(m['source_run_identity_sha256'],'Source run identity')
    require(isinstance(m['source_run'],str) and bool(m['source_run']),'Missing source run')
    audit=m['code_audit']; si.keys(audit,('git_commit','tracked_files_sha256'),'Code audit')
    require(isinstance(audit['git_commit'],str) and re.fullmatch(r'[a-f0-9]{40}',audit['git_commit']) and
            isinstance(audit['tracked_files_sha256'],dict) and audit['tracked_files_sha256'], 'Invalid code audit')
    for value in audit['tracked_files_sha256'].values(): si.sha256(value,'Code audit')
    e=m['evidence']; si.keys(e,('preprocessing','metaphlan','humann','handoff','taxonomy_replay',
        'humann_effective_settings','clean_counts','warnings','limitation','humann_input_identity_verified'),'Evidence')
    require(e['humann_input_identity_verified'] is True and e['limitation']==ft.WARNING and
            e['handoff']['status']=='passed' and e['taxonomy_replay']['status']=='passed' and
            e['handoff']['sample']==e['taxonomy_replay']['sample']==sample and
            e['handoff']['layout']==m['input']['layout'] and
            e['handoff']['reads']==e['taxonomy_replay']['reads_processed']==sum(e['clean_counts'].values()), 'Invalid validation evidence')
    for tool in ('preprocessing','metaphlan','humann'):
        item=e[tool]; si.keys(item,('trace','command','work_directory'),tool)
        require(item['trace']['status']=='COMPLETED' and item['trace']['exit']=='0' and
                isinstance(item['command'],str) and bool(item['command'].strip()), 'Invalid task evidence')
    si.keys(m['files'],expected_paths(sample,m['input']['layout'],e['clean_counts']),'Result inventory')
    for p,v in m['files'].items():
        si.keys(v,('size_bytes','sha256'),p)
        require(type(v['size_bytes']) is int and v['size_bytes']>=0,'Invalid output size')
        si.sha256(v['sha256'],p)

    h=e['handoff']; replay=e['taxonomy_replay']; qc=qc_path(sample); tp=tax_paths(sample)
    require(h['accounting_sha256']==m['files'][str(qc/'read_accounting.json')]['sha256'], 'Accounting evidence mismatch')
    require(h['stream_order']==list(handoff.STREAMS if m['input']['layout']=='PE' else handoff.STREAMS[:1]) and
            set(h['streams'])==set(e['clean_counts']), 'Handoff evidence stream mismatch')
    for role,stream in h['streams'].items():
        relative=f'clean/{sample}_{role}.fastq.gz'
        require(stream['source']==relative and stream['reads']==e['clean_counts'][role] and
                stream['source_sha256']==m['files'][str(qc/relative)]['sha256'], 'Clean stream evidence mismatch')
    require(replay['humann_sha256']==m['files'][str(tp['humann'])]['sha256'] and
            replay['research_sha256']==m['files'][str(tp['research'])]['sha256'], 'Taxonomy evidence mismatch')


def verify(run,sample):
    """Full byte-integrity check; no original FASTQ, work cache or live repo needed.

    This trusts a certificate from the controlled publication path, not an
    arbitrary user-authored manifest. It is not a second biological analysis.
    """
    run=si.lp.safe_path(str(run),'Run directory'); si.sample_id(sample)
    dest=Path(ROOT)/sample
    marker=json_file(run,dest/READY)
    si.keys(marker,('schema_version','sample','manifest_sha256'),'Completion marker')
    require(type(marker['schema_version']) is int and marker['schema_version']==SCHEMA and marker['sample']==sample,'Invalid completion marker')
    m,digest=db.read_json(path_in(run,dest/MANIFEST))
    require(digest==marker['manifest_sha256'],'Completion manifest checksum mismatch')
    validate_manifest(m,sample)
    for p,expected in m['files'].items():
        require(file_record(path_in(run,p))==expected,f'Output integrity mismatch: {p}')
    require(ft.verify_log(path_in(run,dest/LOG))==m['evidence']['humann_effective_settings'], 'Effective HUMAnN evidence mismatch')
    require(json_file(run,dest/READY)==marker and db.hash_file(path_in(run,dest/MANIFEST))==digest,'Certificate changed during verification')
    return m
