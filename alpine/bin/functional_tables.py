#!/usr/bin/env python3
"""007A: official HUMAnN 3.9 regrouping and CPM, strict sample-keyed merging.
Invoked in an isolated Nextflow task; never rewrite native tables or references.
"""
import argparse
import csv
import hashlib
import heapq
import itertools
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys

NATIVE = ('genefamilies', 'pathabundance', 'pathcoverage')
REGROUP = {'ko': ('--custom', 'map_ko_uniref90.txt.gz'),
           'ec': ('--custom', 'map_level4ec_uniref90.txt.gz'),
           'reactions': ('--groups', 'uniref90_rxn')}
ABUNDANCE = ('genefamilies', 'pathabundance', *REGROUP)
WARNING = ('Preliminary HUMAnN 3.9 results: nucleotide subject coverage at 50% '
           'is order-dependent when reference sequences share a UniRef ID. '
           'KO, EC, reaction and pathway estimates can inherit this error. '
           'Cysteine-degradation annotations are not independently validated; '
           'they measure putative genetic potential, not activity or H2S production.')
BUG_URL = 'https://forum.biobakery.org/t/output-depends-on-read-order-due-to-ambiguous-protein-length-assignment-in-blastx-coverage/8090'
NUMERIC_SETTINGS = {'prescreen threshold': .01, 'nucleotide identity threshold': 0,
                    'nucleotide query coverage threshold': 90, 'nucleotide subject coverage threshold': 50,
                    'translated identity threshold': 80, 'translated query coverage threshold': 90,
                    'translated subject coverage threshold': 50, 'evalue threshold': 1}
TEXT_SETTINGS = {'bowtie2 options': '--very-sensitive', 'diamond options': '--top 1 --outfmt 6',
                 'search mode': 'uniref90', 'translated search': 'diamond',
                 'minpath': 'on', 'gap fill': 'on', 'xipe': 'off',
                 'remove stratified output': 'False', 'output file format': 'tsv',
                 'bypass prescreen': 'False', 'bypass nucleotide search': 'False',
                 'bypass nucleotide index': 'False', 'bypass translated search': 'False'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def samples(sheet):
    with sheet.open(newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        require(reader.fieldnames == ['sample', 'assay', 'read_1', 'read_2'], 'Unexpected sample sheet columns')
        ids = [r['sample'] for r in reader]
    require(ids and len(set(ids)) == len(ids) and all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', s) for s in ids), 'Invalid sample IDs')
    return ids


def table(path, sample, feature):
    """Check original column identity, finite values and unique feature IDs."""
    rows = {}
    with path.open(newline='') as f:
        reader = csv.reader(f, delimiter='\t')
        header = next(reader, [])
        expected = '# Pathway' if feature.startswith('path') else '# Gene Family'
        # HUMAnN preserves the original sample column during regroup/renorm.
        suffix = '_Coverage' if feature == 'pathcoverage' else '_Abundance' if feature == 'pathabundance' else '_Abundance-RPKs'
        require(header == [expected, sample + suffix], f'{path}: unexpected header {header!r}')
        for row in reader:
            require(len(row) == 2 and row[0] and row[0] not in rows, f'{path}: malformed or duplicate feature')
            value = float(row[1])
            require(math.isfinite(value) and value >= 0, f'{path}: invalid abundance')
            if feature == 'pathcoverage':
                require(value <= 1, f'{path}: pathway coverage > 1')
            rows[row[0]] = row[1]
    require(rows, f'{path}: empty table')
    return rows


def write_sorted(path, sample, rows):
    with path.open('x', newline='') as f:
        writer = csv.writer(f, delimiter='\t', lineterminator='\n')
        writer.writerow(['feature', sample])
        writer.writerows((k, rows[k]) for k in sorted(rows))


def verify_cpm(raw, cpm):
    require(raw.keys() == cpm.keys(), 'CPM normalization changed feature identities')
    denominator = math.fsum(float(v) for k, v in raw.items() if '|' not in k)
    for k, value in raw.items():
        expected = float(value) / denominator * 1e6 if denominator else 0
        # HUMAnN 3.9 writes six significant digits. Compare per-row, not only sums.
        require(math.isclose(float(cpm[k]), expected, rel_tol=6e-6, abs_tol=1e-9), f'Incorrect CPM for {k}')
    return denominator


def verify_log(path):
    settings = {}
    for line in path.read_text().splitlines():
        if ' = ' in line:
            key, value = line.split(' = ', 1)
            if key in NUMERIC_SETTINGS or key in TEXT_SETTINGS:
                require(key not in settings, f'{path}: duplicate effective setting {key}')
                settings[key] = value.strip()
    for key, value in NUMERIC_SETTINGS.items():
        require(key in settings and float(settings[key]) == value, f'{path}: unexpected effective setting {key}')
    for key, value in TEXT_SETTINGS.items():
        require(settings.get(key) == value, f'{path}: unexpected effective setting {key}')
    return settings


def work_paths(run, ids):
    """Identify the completed HUMAnN tasks from trace; no fuzzy sample matching."""
    paths = {}
    with (run/'analysis/reports/trace.tsv').open(newline='') as f:
        for row in csv.DictReader(f, delimiter='\t'):
            match = re.fullmatch(r'MGX:FUNCTIONAL_PROFILING:humann \(([^)]+)\)', row['name'])
            if not match:
                continue
            sample = match[1]
            require(sample in ids and sample not in paths and row['status'] == 'COMPLETED' and row['exit'] == '0', 'Unexpected HUMAnN trace entry')
            task_hash = row['hash']
            require(re.fullmatch(r'[a-f0-9]{2}/[a-f0-9]+', task_hash), 'Invalid task hash')
            matches = list((run/'analysis/work').glob(task_hash+'*'))
            require(len(matches) == 1 and matches[0].is_dir(), f'Cannot locate unique HUMAnN work directory: {task_hash}')
            paths[sample] = matches[0]
    require(set(paths) == set(ids), 'Missing HUMAnN task in trace')
    return paths


def command(args):
    print('EXEC', json.dumps([str(a) for a in args]), flush=True)
    subprocess.run([str(a) for a in args], check=True)


def merge(paths, ids, dest):
    """Stream sorted per-sample tables, keeping only one feature across samples."""
    def rows(path, i):
        with path.open(newline='') as f:
            reader = csv.reader(f, delimiter='\t')
            require(next(reader, []) == ['feature', ids[i]], f'Wrong sample header: {path}')
            previous = None
            for key, value in reader:
                require(previous is None or previous < key, f'Unsorted or duplicate feature: {path}')
                previous = key
                yield key, i, value
    with dest.open('x', newline='') as f:
        writer = csv.writer(f, delimiter='\t', lineterminator='\n')
        writer.writerow(['feature', *ids])
        for key, records in itertools.groupby(heapq.merge(*(rows(p, i) for i, p in enumerate(paths))), key=lambda r:r[0]):
            values = ['0'] * len(ids)
            for _, i, value in records:
                values[i] = value
            writer.writerow([key, *values])


def build(run, utility, out, execute=command, *, certified=None):
    ids = samples(run/'samplesheet.csv')
    if certified is None:
        # Legacy pilot remains capped and checks original task work.
        require(len(ids) <= 3, '007A development pilot limited to three samples')
        with (run/'results/pipeline_info/software_versions.tsv').open(newline='') as f:
            versions = {r['tool']: r['version'] for r in csv.DictReader(f, delimiter='\t')}
        require(versions.get('humann') == '3.9' and versions.get('metaphlan', '').split(' ')[0] == '4.1.1', 'Unexpected profiling software version')
        work = work_paths(run, ids)
    else:
        require(set(certified) == set(ids), 'Certified functional sample inventory mismatch')
    native = run/'results/humann/humann_v37/main'
    for filename in ('map_ko_uniref90.txt.gz', 'map_level4ec_uniref90.txt.gz'):
        require((utility/filename).is_file(), f'Missing locked mapping {filename}')
    require(not out.exists(), f'Output exists: {out}')
    scratch = Path('functional_intermediates')
    scratch.mkdir()  # fail rather than reuse stale intermediates
    out.mkdir()
    (out/'merged').mkdir(); (out/'logs').mkdir()
    if certified is None: (out/'per_sample').mkdir()
    report = {'status':'passed', 'humann':'3.9', 'sample_order':ids, 'limitation':WARNING,
              'bug_url':BUG_URL, 'normalization':'HUMAnN community CPM; special features included; coverage not normalized',
              'regrouping':{'ko':'locked map_ko_uniref90.txt.gz', 'ec':'locked map_level4ec_uniref90.txt.gz',
                            'reactions':'HUMAnN 3.9 bundled uniref90_rxn'},
              'samples':{}, 'merged_files':{}, 'utility_mapping_sha256':{f:sha(utility/f) for f in ('map_ko_uniref90.txt.gz','map_level4ec_uniref90.txt.gz')}}
    if (run/'run-identity.json').is_file() and json.loads((run/'run-identity.json').read_text())['mode']=='integrated_pilot':
        from profile_handoff import verify
        handoff = verify(run)
        (out/'profile_handoff.json').write_text(json.dumps(handoff,indent=2)+'\n')
    for sample in ids:
        temp = scratch/sample; temp.mkdir()
        dest = out/'per_sample'/sample
        if certified is None: dest.mkdir()
        logs = out/'logs'/sample; logs.mkdir()
        if certified is None:
            source_log = work[sample]/'humann-effective.log'
        else:
            source_log = run/'sample_manifests'/sample/'humann-effective.log'
            task_command = certified[sample]['evidence']['humann']['command']
        settings = verify_log(source_log)
        if certified is not None:
            require(settings == certified[sample]['evidence']['humann_effective_settings'], 'Certified effective settings changed')
        shutil.copyfile(source_log, logs/'humann-effective.log')
        if certified is None:
            shutil.copyfile(work[sample]/'.command.sh', logs/'command.sh')
        else:
            (logs/'command.sh').write_text(task_command)
        stats = {'effective_settings':settings,'native_sha256':{},'community_denominators':{},'feature_counts':{}}
        raw_paths = {}
        for feature in NATIVE:
            src = native/f'{sample}_{feature}_humann_v37.tsv'
            rows = table(src, sample, feature)
            raw_paths[feature] = src
            stats['native_sha256'][feature] = sha(src)
            if certified is None:
                shutil.copyfile(src, dest/f'{feature}.native.tsv')
            write_sorted(temp/f'{feature}.native.tsv', sample, rows)
        genes = table(raw_paths['genefamilies'],sample,'genefamilies')
        for feature, (flag, mapping) in REGROUP.items():
            path = temp/f'{feature}.original.tsv'
            execute(['humann_regroup_table','--input',raw_paths['genefamilies'],flag,utility/mapping if flag=='--custom' else mapping,
                     '--function','sum','--ungrouped','Y','--protected','Y','--output',path])
            raw_paths[feature] = path
            grouped = table(path,sample,feature)
            for key in genes:
                if key.split('|',1)[0] in ('UNMAPPED','UNINTEGRATED'):
                    require(key in grouped and math.isclose(float(grouped[key]),float(genes[key]),rel_tol=1e-12,abs_tol=1e-12), f'{sample}: {feature} lost protected feature {key}')
            write_sorted(temp/f'{feature}.native.tsv',sample,grouped)
        for feature in ABUNDANCE:
            raw = table(raw_paths[feature],sample,feature)
            cpm_path = temp/f'{feature}.normalized.tsv'
            execute(['humann_renorm_table','--input',raw_paths[feature],'--output',cpm_path,'--units','cpm','--mode','community','--special','y'])
            cpm = table(cpm_path,sample,feature)
            stats['community_denominators'][feature] = verify_cpm(raw,cpm)
            stats['feature_counts'][feature] = len(raw)
            write_sorted(temp/f'{feature}.cpm.tsv',sample,cpm)
            if feature in NATIVE and certified is None:
                shutil.copyfile(temp/f'{feature}.cpm.tsv',dest/f'{feature}.cpm.tsv')
        report['samples'][sample] = stats
    names = [f'{f}.{unit}.tsv' for f in ABUNDANCE for unit in ('native','cpm')] + ['pathcoverage.native.tsv']
    for name in names:
        dest = out/'merged'/name
        merge([scratch/s/name for s in ids],ids,dest)
        report['merged_files'][name] = sha(dest)
    (out/'KNOWN_LIMITATIONS.txt').write_text(WARNING+'\n'+BUG_URL+'\nRegrouped reaction abundance is a UniRef-to-reaction sum, not internal pathway inference.\nOne UniRef may contribute to multiple groups; CPM denominators are specific to each regrouped table.\n')
    (out/'validation.json').write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
    print('FUNCTIONAL_TABLES_PASSED',flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run',type=Path,required=True); p.add_argument('--utility-dir',type=Path,required=True)
    args=p.parse_args()
    try:
        # Only write to the current isolated task work directory, never inputs.
        require(Path.cwd().resolve().is_relative_to((args.run/'functional-tables/work').resolve()), 'Must run in the functional-tables task work directory')
        build(args.run,args.utility_dir,Path('functional_humann_3.9'))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        print(f'ERROR: {exc}',file=sys.stderr); return 2
    return 0


if __name__ == '__main__': sys.exit(main())
