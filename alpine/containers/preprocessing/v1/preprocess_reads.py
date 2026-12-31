#!/usr/bin/env python3
"""008A: bounded-memory read QC and strict independent-mate contamination screening.

No contaminated FASTQ/SAM is published. Scratch is private but a killed job can
leave intermediates; inspect/remove failed task scratch under local data policy.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import gzip
from itertools import islice, zip_longest
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import time

FASTP = ('--cut_right', '--cut_right_window_size', '4', '--cut_right_mean_quality', '20',
         '--length_required', '75', '--disable_trim_poly_g', '--qualified_quality_phred', '15',
         '--unqualified_percent_limit', '40', '--n_base_limit', '5', '--average_qual', '0')
TRF = ('2','7','7','80','10','50','500','-h','-ngs')
REFS = {b'GRCh38':1, b'CHM13v2':2, b'PhiX174':3}
PILOT_PROFILE = {'schema_version':1,'fastp_options':list(FASTP),'paired_adapter_detection':True,
                 'host_alignment':'very-sensitive-local','strict_pairs':True,'trf_options':list(TRF),
                 'trf_order':'after_host','low_clean_reads':5000000,'low_retention_percent':50,
                 'high_direct_human_percent_of_raw':20,'low_mean_clean_length':90}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def open_read(path):
    with open(path, 'rb') as f:
        magic = f.read(2)
    return gzip.open(path, 'rb') if magic == b'\x1f\x8b' else open(path, 'rb')


def records(path):
    with open_read(path) as f:
        while True:
            h = f.readline()
            if not h:
                break
            s, p, q = (f.readline() for _ in range(3))
            h,s,p,q = (v.rstrip(b'\r\n') for v in (h,s,p,q))
            require(h.startswith(b'@') and len(h.split()[0]) > 1 and p.startswith(b'+') and
                    bool(s) and len(s) == len(q) and re.fullmatch(rb'[!-~]+',q) and
                    re.fullmatch(rb'[ACGTNacgtn]+',s), f'Invalid four-line Phred33 FASTQ: {path}')
            yield h,s,p,q


def name(record):
    return record[0][1:].split()[0]


def pair_name(n):
    return re.sub(rb'/[12]$', b'', n)


def pairs(a,b):
    for x,y in zip_longest(records(a),records(b)):
        require(x is not None and y is not None and pair_name(name(x)) == pair_name(name(y)),
                'Paired FASTQs differ in length or read order')
        require(not name(x).endswith(b'/2') and not name(y).endswith(b'/1'), 'Swapped mate suffix')
        yield x,y


def stats(path):
    n = bases = 0
    for r in records(path):
        n += 1; bases += len(r[1])
    return n,bases


def write_record(f,r):
    f.write(b'\n'.join(r)+b'\n')


def run_command(cmd,log,commands):
    commands.append(shlex.join(map(str,cmd)))
    with open(log,'wb') as out:
        subprocess.run(list(map(str,cmd)),stdout=out,stderr=subprocess.STDOUT,check=True)


def sam_class(line,record):
    fields = line.rstrip(b'\r\n').split(b'\t')
    require(len(fields)>=11 and pair_name(fields[0])==pair_name(name(record)), 'SAM/FASTQ read identity mismatch')
    flag=int(fields[1])
    require(not flag & (1|256|2048), 'Expected one primary unpaired SAM record per read')
    expected=record[1].upper()
    if flag & 16: expected=expected.translate(bytes.maketrans(b'ACGTN',b'TGCAN'))[::-1]
    require(fields[9].upper()==expected, 'SAM/FASTQ sequence mismatch')
    if flag & 4:
        require(fields[2]==b'*','Unmapped SAM has unexpected reference')
        return 0
    prefix=fields[2].split(b'|',1)[0]
    require(prefix in REFS and b'|' in fields[2], 'Unknown mapped reference prefix')
    return REFS[prefix]


def host_classes(paths, counts, index, threads, log, commands):
    """One combined-index load, independent -U alignments, SAM only in a pipe."""
    flags={k:bytearray() for k in paths}
    active=[k for k in paths if counts[k]]
    if not active:
        return flags
    cmd=['bowtie2','--very-sensitive-local','--seed','0','--reorder','--no-hd','--no-sq',
         '--phred33','--threads',str(threads),'-x',str(index),'-U',','.join(str(paths[k]) for k in active)]
    commands.append(shlex.join(cmd))
    with open(log,'wb') as err, subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=err) as proc:
        try:
            for k in active:
                for r in records(paths[k]):
                    line=proc.stdout.readline()
                    require(bool(line),'Bowtie2 ended before all reads were classified')
                    flags[k].append(sam_class(line,r))
                require(len(flags[k])==counts[k],'FASTQ count changed during host screen')
            require(not proc.stdout.readline(),'Unexpected additional SAM records')
            require(proc.wait()==0,'Bowtie2 failed; inspect private log')
        except BaseException:
            proc.kill(); proc.wait(); raise
    return flags


def filter_reads(paths, flags, output, paired, classify):
    """Preserve pairing; count direct matches and discarded unaligned partners."""
    counts=Counter(); dropped=Counter(); direct=Counter()
    with ExitStack() as stack:
        writers={k:stack.enter_context(gzip.open(output[k],'wb',compresslevel=4)) for k in paths}
        for f in flags.values():
            direct.update(v for v in f if v)
        if paired:
            require(len(flags['R1'])==len(flags['R2']),'Unequal paired flags')
            seen=0
            for i,(a,b) in enumerate(pairs(paths['R1'],paths['R2'])):
                require(i<len(flags['R1']),'Too few flags for pair')
                x,y=flags['R1'][i],flags['R2'][i]; seen+=1
                if x or y:
                    dropped[classify(x,y)]+=2
                    counts['discarded_unmatched_partner']+=int(not x)+int(not y)
                else:
                    write_record(writers['R1'],a); write_record(writers['R2'],b)
                    counts['retained_R1']+=1; counts['retained_R2']+=1
            require(seen==len(flags['R1']),'Too many flags for pairs')
        for k in paths:
            if paired and k in ('R1','R2'): continue
            seen=0
            for i,r in enumerate(records(paths[k])):
                require(i<len(flags[k]),'Too few flags for unpaired reads')
                x=flags[k][i]; seen+=1
                if x: dropped[classify(x,0)]+=1
                else:
                    write_record(writers[k],r); counts['retained_'+k]+=1
            require(seen==len(flags[k]),'Too many flags for unpaired reads')
    require(sum(dropped.values())==sum(direct.values())+counts['discarded_unmatched_partner'], 'Removal accounting mismatch')
    require(sum(dropped.values())+sum(counts['retained_'+k] for k in paths)==sum(map(len,flags.values())), 'Retention accounting mismatch')
    return {'direct':dict(direct),'removed':dict(dropped),'partner_removed':counts['discarded_unmatched_partner'],
            'retained':{k:counts['retained_'+k] for k in paths}}


def contaminant(x,y):
    values={v for v in (x,y) if v}
    if 3 in values and values & {1,2}: return 'mixed_human_phix_pair'
    return 'phix' if 3 in values else 'human'


def trf_chunk(chunk, work):
    # Ordinal names eliminate collisions and avoid putting original read names in TRF output.
    fasta=b''.join(b'>r'+str(i).encode()+b'\n'+r[1]+b'\n' for i,r in enumerate(chunk))
    proc=subprocess.run(['trf','-',*TRF],input=fasta,stdout=subprocess.PIPE,stderr=subprocess.PIPE,cwd=work,check=True)
    flags=bytearray(len(chunk))
    current=None
    for line in proc.stdout.splitlines():
        if not line.strip(): continue
        if line.startswith(b'@'):
            m=re.fullmatch(rb'@r([0-9]+)',line.strip())
            require(m is not None,'Unexpected TRF sequence header')
            current=int(m.group(1)); require(current<len(chunk),'TRF index out of range')
            flags[current]=1
        else:
            require(current is not None and line.split()[0].isdigit(),'Unexpected TRF -ngs output')
    return flags


def repeat_classes(paths,counts,threads,work):
    flags={}
    # At most threads chunks of 10,000 reads in memory at once, no sequence output on disk.
    with ThreadPoolExecutor(max_workers=threads) as pool:
        for k,p in paths.items():
            out=bytearray(); it=records(p)
            while True:
                batch=[]
                for _ in range(threads):
                    chunk=list(islice(it,10000))
                    if not chunk: break
                    batch.append(chunk)
                if not batch: break
                for result in pool.map(lambda c:trf_chunk(c,work),batch): out.extend(result)
            require(len(out)==counts[k],'TRF input count mismatch'); flags[k]=out
    return flags


def fastqc(paths, stage, sample, work, dest, threads, commands):
    dest.mkdir(); links=work/('fastqc_'+stage); links.mkdir()
    inputs=[]
    for k,p in paths.items():
        if not stats(p)[0]: continue
        ext='.fastq.gz' if p.name.endswith('.gz') else '.fastq'
        link=links/(sample+'_'+stage+'_'+k+ext); link.symlink_to(p.absolute()); inputs.append(link)
    if inputs:
        run_command(['fastqc','--threads',str(min(threads,len(inputs))),'--noextract','--outdir',dest,*inputs],dest/'fastqc.log',commands)
        require(len(list(dest.glob('*_fastqc.zip')))==len(inputs),'Missing FastQC outputs')


def preprocess(sample, read1, read2, index, dest, threads, profile=None):
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*',sample) and 1<=threads<=16,'Invalid sample/threads')
    require(not dest.exists() and dest.parent.is_dir(),'Output must be a new directory under the task')
    raw={'R1':read1.absolute()}; paired=read2 is not None
    if paired: raw['R2']=read2.absolute()
    for p in raw.values():
        require(p.is_file() and p.name.endswith(('.fq','.fastq','.fq.gz','.fastq.gz')),'Unsupported FASTQ input')
        with p.open('rb') as f: require((f.read(2)==b'\x1f\x8b')==p.name.endswith('.gz'),'FASTQ extension/compression mismatch')
        require(not (dest.resolve()==p.resolve().parent or p.resolve().parent in dest.resolve().parents),'Output under raw read directory')
    if paired: require(not read1.samefile(read2),'Mate files are identical')
    profile=profile or PILOT_PROFILE
    require(profile==PILOT_PROFILE,'Unsupported preprocessing pilot settings')
    start=time.monotonic(); commands=[]
    with tempfile.TemporaryDirectory(prefix='.private-qc-',dir=dest.parent) as d:
        work=Path(d); stage=work/'publish'; stage.mkdir(); reports=stage/'reports'; reports.mkdir(); clean=stage/'clean'; clean.mkdir()
        if paired:
            raw_count=2*sum(1 for _ in pairs(*raw.values()))
        else: raw_count=stats(read1)[0]
        require(raw_count>0,'Empty raw FASTQ')
        fastqc(raw,'raw',sample,work,reports/'fastqc_raw',threads,commands)
        keys=['R1','R2','orphan1','orphan2'] if paired else ['R1']
        trimmed={k:work/(k+'.trim.fastq.gz') for k in keys}
        cmd=['fastp','--in1',read1,'--out1',trimmed['R1'],'--thread',str(min(threads,16)),*profile['fastp_options'],
             '--report_title',sample,'--json',reports/(sample+'_fastp.json'),'--html',reports/(sample+'_fastp.html')]
        if paired:
            cmd+=['--in2',read2,'--out2',trimmed['R2'],'--unpaired1',trimmed['orphan1'],
                  '--unpaired2',trimmed['orphan2'],'--detect_adapter_for_pe']
        run_command(cmd,reports/'fastp.log',commands)
        counts={k:0 for k in trimmed}
        for k,p in trimmed.items():
            for r in records(p):
                require(len(r[1])>=75,'fastp output contains a read shorter than the agreed minimum')
                counts[k]+=1
        if paired: require(sum(1 for _ in pairs(trimmed['R1'],trimmed['R2']))==counts['R1'],'Trimmed pairing mismatch')
        require(sum(counts.values())<=raw_count,'fastp produced excess reads')
        report=json.loads((reports/(sample+'_fastp.json')).read_text())
        require(report['summary']['before_filtering']['total_reads']==raw_count,'fastp raw read accounting mismatch')
        # fastp PE summary may exclude quality orphans; use actual FASTQ counts.
        host_start=time.monotonic()
        flags=host_classes(trimmed,counts,index,threads,reports/'bowtie2.log',commands)
        screened={k:work/(k+'.screened.fastq.gz') for k in keys}
        host=filter_reads(trimmed,flags,screened,paired,contaminant)
        host_seconds=time.monotonic()-host_start
        del flags
        for p in trimmed.values(): p.unlink()
        trf_start=time.monotonic()
        commands.append('TRF per-read chunks: '+shlex.join(['trf','-',*TRF]))
        repeats=repeat_classes(screened,host['retained'],threads,work)
        final={k:clean/(sample+'_'+k+'.fastq.gz') for k in keys}
        trf=filter_reads(screened,repeats,final,paired,lambda x,y:'repeat')
        trf_seconds=time.monotonic()-trf_start
        for p in screened.values(): p.unlink()
        final_stats={k:stats(p) for k,p in final.items()}
        require({k:v[0] for k,v in final_stats.items()}==trf['retained'],'Final FASTQ count mismatch')
        n=sum(v[0] for v in final_stats.values()); bases=sum(v[1] for v in final_stats.values())
        fastqc(final,'clean',sample,work,reports/'fastqc_clean',threads,commands)
        removed_quality=raw_count-sum(counts.values()); removed_host=sum(host['removed'].values()); removed_repeat=sum(trf['removed'].values())
        require(raw_count==removed_quality+removed_host+removed_repeat+n,'Whole sample accounting mismatch')
        human_direct=sum(host['direct'].get(x,0) for x in (1,2)); phix_direct=host['direct'].get(3,0)
        retention=100*n/raw_count; human_pct=100*human_direct/raw_count; mean=bases/n if n else None
        warnings=[]
        if n<profile['low_clean_reads']: warnings.append('low_clean_reads')
        if retention<profile['low_retention_percent']: warnings.append('low_retention')
        if human_pct>profile['high_direct_human_percent_of_raw']: warnings.append('high_direct_human_hit_fraction_of_raw')
        if mean is None or mean<profile['low_mean_clean_length']: warnings.append('low_or_missing_mean_clean_length')
        if not n: warnings.append('no_clean_reads')
        result={'status':'passed','sample':sample,'layout':'PE' if paired else 'SE','raw_reads':raw_count,
                'after_fastp':counts,'quality_removed':removed_quality,'host_screen':host,'repeat_screen':trf,
                'contamination_removed':removed_host,'repeat_removed':removed_repeat,'human_direct_hits':human_direct,
                'phix_direct_hits':phix_direct,'clean_reads':n,'clean_bases':bases,'mean_clean_length':mean,
                'retention_percent':retention,'direct_human_percent_of_raw':human_pct,'clean_files':{k:str(p.relative_to(stage)) for k,p in final.items()},
                'warnings':warnings,'profile':profile,'seconds':{'host':host_seconds,'trf':trf_seconds,'total':time.monotonic()-start}}
        (stage/'read_accounting.json').write_text(json.dumps(result,indent=2,sort_keys=True)+'\n')
        (reports/'commands.txt').write_text('\n'.join(commands)+'\n')
        stage.rename(dest)
    return result


def readonly(p):
    require(os.statvfs(p).f_flag & os.ST_RDONLY,'Expected read-only mount: '+str(p))


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--sample',required=True); p.add_argument('--read1',required=True,type=Path); p.add_argument('--read2',type=Path); p.add_argument('--index',required=True,type=Path); p.add_argument('--threads',type=int,required=True); p.add_argument('--output',required=True,type=Path); p.add_argument('--profile',required=True,type=Path)
    a=p.parse_args()
    # CLI used in actual container only. Test functions exercise synthetic fixtures separately.
    for path in [a.read1,*([a.read2] if a.read2 else []),a.index.parent]: readonly(path)
    # Never derive an @-containing executable/data prefix from physical cwd.
    logical=Path(os.environ.get('PWD',''))
    require(logical.is_absolute() and re.fullmatch(r'/[A-Za-z0-9_./-]+',str(logical)) and logical.samefile('.'),
            'Task PWD is not a verified @-free alias; inspect actual task environment')
    require(not a.output.is_absolute() and len(a.output.parts)==1 and a.output.name==a.sample, 'Output must be the sample directory directly inside task cwd')
    require(a.index==Path('/db/host/combined_bowtie2/data/human_combined'),'Unexpected host index')
    for suffix in ('1','2','3','4','rev.1','rev.2'):
        readonly(Path(str(a.index)+'.'+suffix+'.bt2l'))
    result=preprocess(a.sample,a.read1,a.read2,a.index,(logical/a.output),a.threads,json.loads(a.profile.read_text()))
    print('PREPROCESS_SAMPLE_PASSED',result['sample'],result['raw_reads'],result['clean_reads'])

if __name__=='__main__': main()
