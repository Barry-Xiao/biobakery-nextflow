#!/usr/bin/env python3
"""Validate native MetaPhlAn 4.1.1 dual profiles; merge small taxonomic tables.

The source profiles are never rewritten. Unclassified abundance and estimated
read counts use different MetaPhlAn estimators; neither is a raw read count.
"""
import argparse
import csv
import hashlib
import json
import math
import re
import shlex
from pathlib import Path

INDEX = 'mpa_vJun23_CHOCOPhlAnSGB_202403'
HUMANN = ['clade_name', 'NCBI_tax_id', 'relative_abundance', 'additional_species']
RESEARCH = ['clade_name', 'clade_taxid', 'relative_abundance', 'coverage',
            'estimated_number_of_reads_from_the_clade']
RANKS = dict(p='phylum', c='class', o='order', f='family', g='genus', s='species')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def number(value, label):
    v = float(value)
    require(math.isfinite(v) and v >= 0, f'Invalid {label}: {value}')
    return v


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_profile(path, research):
    header = RESEARCH if research else HUMANN
    lines = path.read_text().splitlines()
    require(lines and lines[0] == '#' + INDEX, f'{path}: wrong index')
    counts = [int(m[1]) for line in lines if (m := re.fullmatch(r'#(\d+) reads processed', line))]
    require(len(counts) == 1 and counts[0] > 0, f'{path}: invalid processed read count')
    rows = {}; found = False
    for line in lines[1:]:
        if line == '#' + '\t'.join(header):
            require(not found, f'{path}: repeated header')
            found = True
        elif line.startswith('#') or not line:
            continue
        else:
            fields = line.split('\t')
            require(found and len(fields) == len(header), f'{path}: malformed profile row')
            name = 'UNCLASSIFIED' if fields[0].upper() == 'UNCLASSIFIED' else fields[0]
            require(name not in rows, f'{path}: repeated clade {name}')
            require(name == 'UNCLASSIFIED' or name.startswith('k__'), f'{path}: unexpected clade {name}')
            abundance = number(fields[2], 'relative abundance')
            require(abundance <= 100, f'{path}: abundance >100')
            row = {'taxid': fields[1], 'relative_abundance': abundance}
            if research:
                row['coverage'] = None if fields[3] == '-' else number(fields[3], 'coverage')
                row['estimated_read_counts'] = None if fields[4] == '-' else number(fields[4], 'estimated reads')
                require(row['estimated_read_counts'] is None or row['estimated_read_counts'].is_integer(),
                        f'{path}: noninteger estimated read count')
            rows[name] = row
    require(found and rows, f'{path}: empty profile')
    return counts[0], rows, lines


def metadata(mapping):
    # Native 4.1.1 uncompressed mapping writes these two fields at EOF.
    with mapping.open('rb') as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 4096))
        tail = f.read().decode('ascii', errors='replace').splitlines()
    require(len(tail) >= 2 and tail[-2].startswith('#nreads\t') and tail[-1].startswith('#avg_read_length\t'),
            f'{mapping}: missing mapping metadata')
    n = int(tail[-2].split('\t')[1]); avg = number(tail[-1].split('\t')[1], 'average read length')
    require(n > 0 and avg > 0, f'{mapping}: invalid mapping metadata')
    return n, avg


def command_check(lines, mode, analysis, mapping, research):
    # The tagged MetaPhlAn release writes its actual argv on the second line.
    require(len(lines) > 1 and lines[1].startswith('#'), 'Missing native command record')
    args = shlex.split(lines[1][1:])
    def option(flag):
        require(args.count(flag) == 1 and args.index(flag) + 1 < len(args), f'Missing or repeated {flag}')
        return args[args.index(flag) + 1]
    require(option('--input_type') == mode and option('-t') == analysis and option('--index') == INDEX,
            'Unexpected native profiling command')
    require(('--unclassified_estimation' in args) == research, 'Unexpected unclassified setting')
    require(not any(flag in args for flag in ('--subsampling', '--subsampling_paired', '--mapping_subsampling',
        '--ignore_bacteria', '--ignore_archaea', '--ignore_eukaryotes', '--ignore_ksgbs', '--ignore_usgbs')),
        'Unexpected subsampling or taxon filtering')
    if research:
        require(Path(args[1]).name == mapping.name and '--bowtie2out' not in args and '--samout' not in args,
                'Research command does not replay the native mapping')
    else:
        require(Path(option('--bowtie2out')).name == mapping.name, 'Primary mapping output mismatch')


def validate(a):
    require(a.index == INDEX, 'Unexpected reference index')
    n, avg = metadata(a.mapping)
    nh, h, hlines = read_profile(a.humann, False)
    nr, r, lines = read_profile(a.research, True)
    command_check(hlines, 'fastq', 'rel_ab', a.mapping, False)
    command_check(lines, 'bowtie2out', 'rel_ab_w_read_stats', a.mapping, True)
    require(n == nh == nr, 'Processed read counts differ between mapping and profiles')
    lengths = [number(line.split()[-1], 'average read length') for line in lines if line.startswith('#Average read length ')]
    require(len(lengths) == 1 and math.isclose(lengths[0], avg, rel_tol=1e-12), 'Average read length mismatch')
    require('UNCLASSIFIED' in r, 'Research profile missing unclassified estimate')
    htax = set(h) - {'UNCLASSIFIED'}; rtax = set(r) - {'UNCLASSIFIED'}
    require(htax == rtax, 'Taxa differ between profiles from same mapping')
    unknown = r['UNCLASSIFIED']['relative_abundance']
    fraction = (100 - unknown) / 100
    require(not htax or 'UNCLASSIFIED' not in h, 'Unexpected unclassified row in HUMAnN profile with taxa')
    for clade in htax:
        require(h[clade]['taxid'] == r[clade]['taxid'], f'Taxid mismatch: {clade}')
        # Both outputs round abundances; unclassified estimate is rounded too.
        require(math.isclose(h[clade]['relative_abundance'] * fraction, r[clade]['relative_abundance'],
                             rel_tol=0, abs_tol=0.00003), f'Abundance rescaling mismatch: {clade}')
    require(bool(htax) or (unknown == 100 and h.get('UNCLASSIFIED', {}).get('relative_abundance') == 100), 'Invalid no-taxa profile')
    require(a.primary_seconds >= 0 and a.replay_seconds >= 0, 'Invalid timings')
    report = {'status': 'passed', 'sample': a.sample, 'index': INDEX, 'reads_processed': n,
              'average_read_length': avg, 'unclassified_percent': unknown, 'taxa': len(rtax),
              'primary_seconds': a.primary_seconds, 'replay_seconds': a.replay_seconds,
              'humann_sha256': sha(a.humann), 'research_sha256': sha(a.research)}
    return report


def verify(a):
    report = validate(a)
    with a.report.open('x') as f:
        json.dump(report, f, indent=2, sort_keys=True); f.write('\n')


def merge(run, *, certified_ids=None, output=None):
    # Executed in the existing controller: no extra scheduler submission.
    with (run / 'samplesheet.csv').open(newline='') as f:
        ids = [r['sample'] for r in csv.DictReader(f)]
    require(ids and len(set(ids)) == len(ids), 'Expected unique sample IDs')
    if certified_ids is None:
        require(len(ids) <= 3 and output is None, 'Expected unique pilot sample IDs (maximum three)')
    else:
        require(ids == certified_ids and output is not None, 'Certified taxonomy sample inventory mismatch')
    require(all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', s) for s in ids), 'Invalid sample ID')
    source = run / 'results' / 'metaphlan' / INDEX
    reports = {}; rows = {}; taxids = {}; native = {}
    for sample in ids:
        stem = source / f'{sample}_{INDEX}'
        h = Path(str(stem) + '_profile.tsv'); r = Path(str(stem) + '_research.tsv')
        report = json.loads(Path(str(stem) + '_research.json').read_text())
        require(report['status'] == 'passed' and report['sample'] == sample and report['index'] == INDEX,
                f'{sample}: invalid replay report')
        require(report['humann_sha256'] == sha(h) and report['research_sha256'] == sha(r), f'{sample}: profile changed')
        n, rows[sample], _ = read_profile(r, True)
        require(n == report['reads_processed'], f'{sample}: invalid read count')
        for clade, row in rows[sample].items():
            require(clade not in taxids or taxids[clade] == row['taxid'], f'Conflicting taxid: {clade}')
            taxids[clade] = row['taxid']
        reports[sample] = report
        if certified_ids is not None:
            nh, native[sample], _ = read_profile(h, False)
            require(nh == n, 'Native profile read count mismatch')
    out = output if output is not None else run / 'results' / 'taxonomy_metaphlan_4.1.1'
    out.mkdir(exist_ok=False)
    clades = sorted(taxids)
    metrics = ('relative_abundance', 'estimated_read_counts', 'coverage')

    def value(s, c, metric):
        if c not in rows[s]:
            return None if c == 'UNCLASSIFIED' and metric == 'coverage' else 0.0
        return rows[s][c][metric]

    def write(folder, selected, metric, renorm=False):
        folder.mkdir(parents=True, exist_ok=True)
        sums = {s: sum(value(s, c, metric) for c in selected) for s in ids} if renorm else {}
        with (folder / (metric + ('_renorm' if renorm else '') + '.tsv')).open('x', newline='') as f:
            w = csv.writer(f, delimiter='\t', lineterminator='\n')
            w.writerow(['clade_name', *ids])
            for c in selected:
                vals = [value(s, c, metric) for s in ids]
                if renorm:
                    vals = [v * 100 / sums[s] if sums[s] else None for s, v in zip(ids, vals)]
                w.writerow([c, *('NA' if v is None else v for v in vals)])
        return sums

    for metric in metrics:
        write(out / 'all_taxa', clades, metric)
    denominators = {}
    for rank, label in RANKS.items():
        selected = [c for c in clades if c.startswith('k__Bacteria|') and c.split('|')[-1].startswith(rank + '__')]
        folder = out / 'bacteria_only' / label
        for metric in metrics:
            write(folder, selected, metric)
        denominators[label] = write(folder, selected, 'relative_abundance', True)
    if certified_ids is not None:
        with (out/'humann_compatible_relative_abundance.tsv').open('x', newline='') as f:
            w = csv.writer(f, delimiter='\t', lineterminator='\n'); w.writerow(['clade_name', *ids])
            for c in sorted(set().union(*(set(v) for v in native.values()))):
                w.writerow([c, *[native[s].get(c, {}).get('relative_abundance', 0.0) for s in ids]])
    with (out / 'taxids.tsv').open('x', newline='') as f:
        w = csv.writer(f, delimiter='\t', lineterminator='\n'); w.writerow(['clade_name', 'clade_taxid'])
        w.writerows((c, taxids[c]) for c in clades)
    (out / 'README.txt').write_text('Native profiles and marker mappings remain in results/metaphlan/' + INDEX + '\n'
        'Relative abundance uses MetaPhlAn unclassified estimation. Estimated reads are model-based, not raw counts.\n'
        'Unclassified abundance and estimated read counts use different estimators; do not derive one from the other.\n'
        'Coverage is native MetaPhlAn clade coverage, not percentage breadth. NA indicates unavailable native value.\n'
        'Absent taxa are zero-filled; zero bacterial denominator yields NA. Do not sum across ranks.\n'
        'Bacteria-only renormalization is independent at each rank; no additional taxon filtering.\n'
        'HUMAnN-compatible merged relative abundance is distinct from the research table (no unclassified estimation).\n')
    with (out / 'validation.json').open('x') as f:
        json.dump({'status': 'passed', 'index': INDEX, 'sample_order': ids, 'samples': reports,
                   'bacterial_relative_abundance_denominators': denominators}, f, indent=2, sort_keys=True); f.write('\n')


def main():
    p = argparse.ArgumentParser(description=__doc__); sub = p.add_subparsers(dest='action', required=True)
    v = sub.add_parser('verify')
    for flag in ('sample', 'index'):
        v.add_argument('--' + flag, required=True)
    for flag in ('mapping', 'humann', 'research', 'report'):
        v.add_argument('--' + flag, required=True, type=Path)
    for flag in ('primary-seconds', 'replay-seconds'):
        v.add_argument('--' + flag, required=True, type=int)
    m = sub.add_parser('merge'); m.add_argument('--run', required=True, type=Path)
    a = p.parse_args()
    if a.action == 'verify':
        verify(a)
    else:
        merge(a.run)


if __name__ == '__main__':
    main()
