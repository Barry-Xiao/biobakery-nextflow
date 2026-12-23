#!/usr/bin/env python3
"""Make a deterministic first-N read subset for technical testing only.
Use approved storage. Raw human-containing subsets are not suitable for smoke mode.
"""
import argparse, gzip, itertools, re
from pathlib import Path

def reads(path):
    opener=gzip.open if str(path).endswith('.gz') else open
    with opener(path,'rt') as f:
        while True:
            h=f.readline()
            if not h: return
            seq,plus,qual=[f.readline() for _ in range(3)]
            if not h.startswith('@') or not plus.startswith('+') or not seq.strip() or len(seq.rstrip('\r\n'))!=len(qual.rstrip('\r\n')): raise ValueError(f'Malformed FASTQ: {path}')
            yield h,seq,plus,qual

def key(rec): return re.sub(r'/[12]$','',rec[0].split()[0])

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--r1',required=True); p.add_argument('--r2'); p.add_argument('--n',type=int,default=1000000); p.add_argument('--outdir',required=True); a=p.parse_args()
    if a.n<1: p.error('--n must be positive')
    d=Path(a.outdir); d.mkdir(parents=True,exist_ok=False)
    n=0
    with gzip.open(d/'toy_R1.fastq.gz','wt') as x:
        if a.r2:
            with gzip.open(d/'toy_R2.fastq.gz','wt') as y:
                for r,s in itertools.islice(itertools.zip_longest(reads(a.r1),reads(a.r2)),a.n):
                    if r is None or s is None or key(r)!=key(s): raise ValueError('Paired FASTQ mismatch')
                    x.writelines(r); y.writelines(s); n+=1
        else:
            for r in itertools.islice(reads(a.r1),a.n): x.writelines(r); n+=1
    if not n: raise ValueError('Empty FASTQ')
    print(f'Wrote {n} '+('pairs' if a.r2 else 'reads'))
if __name__=='__main__': main()
