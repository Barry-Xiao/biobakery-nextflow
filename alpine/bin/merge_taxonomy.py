#!/usr/bin/env python3
"""Merge MetaPhlAn 4.1.1 read-stat profiles; strict on missing samples/columns.
Input manifest: TSV with sample and profile columns; profile paths absolute.
Missing clades are zero-filled. Zero bacterial denominator is NA, not zero.
"""
import argparse, csv, math
from pathlib import Path

METRICS = {'relative_abundance':'relative_abundance', 'estimated_read_counts':'estimated_number_of_reads_from_the_clade', 'coverage':'coverage'}
RANKS = dict(p='phylum', c='class', o='order', f='family', g='genus', s='species')

def read_profile(path):
    rows = {}; header = None; database = None
    with open(path) as f:
        for line in f:
            if line.startswith('#mpa_'): database = line.strip()
            if line.startswith('#clade_name') or line.startswith('clade_name\t'):
                header = line.lstrip('#').rstrip('\n').split('\t')
                if not set(METRICS.values()).issubset(header): raise ValueError(f'{path}: required read-stat columns missing')
                continue
            if line.startswith('#') or not line.strip(): continue
            if header is None: raise ValueError(f'{path}: profile header missing')
            vals = line.rstrip('\n').split('\t')
            if len(vals) != len(header): raise ValueError(f'{path}: malformed row')
            row = dict(zip(header, vals)); name = row['clade_name']
            if name in rows: raise ValueError(f'{path}: duplicate clade {name}')
            numbers = {k:float(row[v]) for k,v in METRICS.items()}
            if any(not math.isfinite(x) or x<0 for x in numbers.values()): raise ValueError(f'{path}: invalid value')
            rows[name] = numbers
    if not database or header is None: raise ValueError(f'{path}: missing database/header')
    return database, rows

def merge(manifest, output):
    samples = {}; databases = set()
    with open(manifest, newline='') as f:
        for row in csv.DictReader(f, delimiter='\t'):
            name = row['sample']
            if not name or name in samples: raise ValueError('Missing or duplicate sample')
            db, rows = read_profile(row['profile']); databases.add(db); samples[name] = rows
    if not samples or len(databases)!=1: raise ValueError('Expected profiles from one database and at least one sample')
    if not next(iter(databases)).startswith('#mpa_vJun23_CHOCOPhlAnSGB_202403'): raise ValueError('Unexpected MetaPhlAn database')
    clades = sorted(set().union(*(set(r) for r in samples.values())))
    output = Path(output); output.mkdir(parents=True, exist_ok=False)
    def write(folder, metric, selected, renorm=False):
        folder.mkdir(parents=True,exist_ok=True)
        with open(folder/(metric+('_renorm' if renorm else '')+'.tsv'),'w',newline='') as f:
            w=csv.writer(f,delimiter='\t',lineterminator='\n'); w.writerow(['clade_name',*samples])
            def val(s,c): return samples[s].get(c,{}).get(metric,0.0)
            denom={s:sum(val(s,c) for c in selected) for s in samples} if renorm else {}
            for c in selected:
                v=[(val(s,c)*100/denom[s] if denom[s] else 'NA') if renorm else val(s,c) for s in samples]
                w.writerow([c,*v])
    for m in METRICS: write(output/'all_taxa',m,clades)
    for rank,label in RANKS.items():
        selected=[c for c in clades if c.startswith('k__Bacteria|') and c.split('|')[-1].startswith(rank+'__')]
        folder=output/'bacteria_only'/label
        for m in ('relative_abundance','estimated_read_counts'): write(folder,m,selected)
        write(folder,'relative_abundance',selected,True)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('manifest'); p.add_argument('output'); a=p.parse_args(); merge(a.manifest,a.output)
