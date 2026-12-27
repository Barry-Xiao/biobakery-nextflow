#!/usr/bin/env python3
"""Trusted 006B-2 builder. Only database_manager may publish a release.
Host: adopt audited bytes or fetch pinned sources. Container: build/check data.
No writes to a completed bundle; no Nextflow large-file outputs.
"""
import argparse
import bz2
import fcntl
import gzip
import importlib.metadata
import json
import os
from pathlib import Path, PurePosixPath
import pickle
import re
import shutil
import subprocess
import sys
import tarfile

from database_manager import (Manager, DatabaseError, atomic_json, directory,
    regular, present, require, read_json, hash_file, inspect_tree, relative,
    sync_dir, load_lock)
from reference_source_audit import fetch, hash_pair, checksum_text, check_layout

BLOCK = 4 * 1024 * 1024
HERE = Path(__file__).absolute().parent


def command(args, log=None):
    print('+ ' + ' '.join(map(str, args)), file=sys.stderr, flush=True)
    if log is None:
        subprocess.run(list(map(str, args)), check=True, stdout=sys.stderr)
    else:
        try:
            with log.open('w') as f:
                subprocess.run(list(map(str, args)), check=True, stdout=f, stderr=subprocess.STDOUT)
        except subprocess.CalledProcessError:
            with log.open('rb') as f:
                f.seek(max(0,log.stat().st_size-16000)); print(f.read().decode(errors='replace'),file=sys.stderr)
            raise
        print(f'PASS: {args[0]} (log {log.name}, {log.stat().st_size} bytes)',file=sys.stderr,flush=True)


def verify_source(path, spec):
    h = hash_pair(path)
    require(h['sha256'] == spec['sha256'], f'Pinned SHA256 mismatch: {path}; preserve and inspect')
    if 'md5' in spec:
        require(h['md5'] == spec['md5'], f'Pinned MD5 mismatch: {path}')
    return h


def verify_sidecar(path, spec):
    require(regular(path).st_size <= 2*1024*1024, f'Oversized checksum file: {path}')
    require(checksum_text(path.read_bytes(), spec) == spec['md5'], f'Locked MD5 entry mismatch: {path}')
    if 'checksum_sha256' in spec:
        require(hash_file(path) == spec['checksum_sha256'], f'Checksum sidecar SHA256 mismatch: {path}')


def copy_source(src, dest):
    # Only an identified stage and explicitly expected source names reach here.
    # Recopy an interrupted *owned* .part, never overwrite a final source.
    regular(src)
    part = dest.with_name(dest.name + '.part')
    if present(part):
        regular(part)
    require(not present(dest), f'Refusing to replace {dest}')
    with src.open('rb') as a, part.open('wb') as b:
        shutil.copyfileobj(a, b, BLOCK); b.flush(); os.fsync(b.fileno())
    os.rename(part, dest); sync_dir(dest.parent)


def acquire(m, name, stage, allow_download=True):
    spec = m.components[name]; dest = stage/'sources'
    names = {s['name'] for s in spec['sources']} | {s['checksum_name'] for s in spec['sources'] if 'checksum_name' in s}
    require({p.name for p in dest.iterdir()} <= names | {n+'.part' for n in names}, 'Unrecognized staged source files')
    for p in dest.iterdir(): regular(p)
    cache = m.root/f'.{m.version}-source-audit'; base = cache/name
    fd = None
    try:
        if present(cache): directory(cache)
        if present(base):
            directory(base)
            fd = os.open(cache/(name+'.lock'), os.O_RDONLY | os.O_NOFOLLOW)
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            ident, _ = read_json(base/'identity.json'); report, _ = read_json(base/'audit.json')
            old = m.lock['candidate_audit_lock_sha256']
            require(ident['component']==name and ident['lock_sha256']==old and
                    report['component']==name and report['mode']=='audit' and report['candidate_only'] is True and
                    report['lock_sha256']==old, f'Unknown candidate audit: {base}')
            require({x['name'] for x in report['sources']} == {s['name'] for s in spec['sources']}, 'Candidate source inventory mismatch')
            directory(base/'sources')
            require({p.name for p in (base/'sources').iterdir()} == names, 'Audited source inventory changed; do not redownload')
            rows = {x['name']:x for x in report['sources']}
            for s in spec['sources']:
                require(rows[s['name']]['sha256']==s['sha256'], 'Candidate hash differs from approved lock')
        else:
            rows = None
        for s in spec['sources']:
            for filename, url, side in [(s['name'],s['url'],False)] + ([(s['checksum_name'],s['checksum_url'],True)] if 'checksum_name' in s else []):
                p = dest/filename
                if present(p):
                    require(not present(dest/(filename+'.part')), f'Conflicting final and partial source: {p}')
                elif rows is not None:
                    print(f'Reusing audited source {filename}', file=sys.stderr, flush=True)
                    copy_source(base/'sources'/filename, p)
                else:
                    require(allow_download, f'Missing acquired source {p}; run acquisition first')
                    fetch(dest,filename,url,not side,small=side)
                if side:
                    verify_sidecar(p,s)
                    if rows is not None:
                        require(hash_file(p)==rows[s['name']]['checksum_file']['sha256'], 'Audited checksum sidecar changed')
                else:
                    verify_source(p,s)
        require({p.name for p in dest.iterdir()}==names, 'Unexpected source inventory after acquisition')
    finally:
        if fd is not None: os.close(fd)



def source_names(m, name):
    spec = m.components[name]['sources']
    return {s['name'] for s in spec} | {s['checksum_name'] for s in spec if 'checksum_name' in s}


def cache_base(m, name):
    return m.root / f'.{m.version}-source-cache' / name


def cache_identity(m, name):
    return m.stage_identity(name) | {'sources': m.components[name]['sources']}


def verify_cache(m, name, base):
    directory(base)
    require(read_json(base/'identity.json')[0] == cache_identity(m,name), f'Unknown production source cache: {base}')
    require({p.name for p in base.iterdir()} <= {'identity.json','sources'}, f'Unexpected production cache files: {base}')
    directory(base/'sources')


def production_acquire(m, name):
    """Two independent acquisitions can hold shared release guards; no publication."""
    require(name in m.components and m.lock['build_enabled'], 'Unsupported acquisition')
    with m.guard() as release_fd:
        state = m._inspect()[0]
        if state['components'][name] in ('valid','published_unregistered'):
            return {'component':name,'action':'reuse','lock_sha256':m.fingerprint}
        require(release_fd is not None, 'Initialize recognized release before acquisition')
        base = cache_base(m,name); base.parent.mkdir(exist_ok=True); directory(base.parent)
        lock = base.parent/(name+'.lock')
        fd = os.open(lock,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:
            regular(lock); fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if not present(base):
                base.mkdir(); atomic_json(base/'identity.json',cache_identity(m,name)); (base/'sources').mkdir()
            verify_cache(m,name,base)
            # Recover finalized files from a recognized older interrupted stage.
            old = m.stage(name)/'sources'
            if present(old):
                directory(old)
                for filename in source_names(m,name):
                    src = old/filename; dst = base/'sources'/filename
                    if present(src) and not present(dst) and not present(dst.with_name(dst.name+'.part')):
                        copy_source(src,dst)
            acquire(m,name,base)
            return {'component':name,'action':'acquired','lock_sha256':m.fingerprint}
        finally:
            os.close(fd)


def adopt_production_sources(m,name,stage):
    """Called under exclusive manager guard: never download in short build tasks."""
    base = cache_base(m,name); dest = stage/'sources'
    names = source_names(m,name)
    require({p.name for p in dest.iterdir()} <= names | {n+'.part' for n in names}, 'Unrecognized staged source files')
    if {p.name for p in dest.iterdir()} != names:
        directory(base.parent); verify_cache(m,name,base)
        require({p.name for p in (base/'sources').iterdir()} == source_names(m,name), f'Incomplete acquired sources: {base}')
        for filename in source_names(m,name):
            dst=dest/filename
            if not present(dst): copy_source(base/'sources'/filename,dst)
    # Retain prior candidate checks and verify the bytes again, never fetch.
    acquire(m,name,stage,allow_download=False)

def extract_archive(path, dest, count):
    """Flatten vetted regular files only; refuse traversal, links and collisions."""
    entries = {}
    opener = gzip.open if path.name.endswith('.gz') else open
    with opener(path,'rb') as raw:
        with tarfile.open(fileobj=raw,mode='r|') as tf:
            for member in tf:
                p = PurePosixPath(member.name)
                require(not p.is_absolute() and '..' not in p.parts and '\\' not in member.name, f'Unsafe tar entry: {member.name}')
                if member.isdir(): continue
                require(member.isfile() and member.size>0 and p.name, f'Unsupported tar member: {member.name}')
                relative(p.name)
                out = dest/p.name
                require(not present(out), f'Archive basename collision: {p.name}')
                with tf.extractfile(member) as src, out.open('xb') as dst:
                    shutil.copyfileobj(src,dst,BLOCK)
                require(out.stat().st_size==member.size, f'Incomplete extraction: {out}')
                entries[p.name]=member.size
        for _ in iter(lambda:raw.read(BLOCK),b''): pass
    require(len(entries)==count, f'Unexpected member count in {path}: {len(entries)} != {count}')
    return entries


def checked_compressed(path, first_test):
    opener = bz2.open if path.suffix=='.bz2' else gzip.open
    with opener(path,'rb') as stream:
        first=stream.readline(); require(first_test(first), f'Unexpected content: {path}')
        for _ in iter(lambda:stream.read(BLOCK),b''): pass


def marker_probe(path):
    tail=''
    with bz2.open(path,'rt',encoding='ascii') as f:
        for raw in f:
            line=raw.strip()
            if line.startswith('>'):
                tail=''; continue
            combined=tail+line.upper(); match=re.search('[ACGT]{150}',combined)
            if match: return match.group()
            tail=combined[-149:]
    raise DatabaseError(f'No unambiguous 150bp marker in {path}')


def make_host(sources, spec, work, data):
    seen=set(); expected={}; probes={}
    with (work/'combined.fasta').open('x') as fasta, (data/'reference_sequences.tsv').open('x') as stats:
        stats.write('source\tsequence_count\tbases\n')
        for label,prefix,s in zip(spec['index']['reference_order'],spec['index']['header_prefixes'],spec['sources']):
            count=bases=0; token=None; seq_len=0; tail=''; probe=None
            path=sources/s['name']; opener=gzip.open if path.suffix=='.gz' else open
            with opener(path,'rt',encoding='ascii') as f:
                for raw in f:
                    line=raw.strip()
                    if not line: continue
                    if line.startswith('>'):
                        if token is not None: require(seq_len>0, f'Empty FASTA record: {token}')
                        token=line[1:].split()[0]; key=prefix+token
                        require(key not in seen, f'Duplicate FASTA ID: {key}')
                        if label=='PhiX174': require(token=='NC_001422.1','Wrong PhiX accession')
                        seen.add(key); count+=1; seq_len=0; tail=''; fasta.write('>'+key+'\n')
                    else:
                        require(token is not None and re.fullmatch('[ACGTRYSWKMBDHVNacgtryswkmbdhvn]+',line), f'Invalid FASTA: {path}')
                        line=line.upper(); seq_len+=len(line); bases+=len(line); fasta.write(line+'\n')
                        if probe is None:
                            combined=tail+line; match=re.search('[ACGT]{150}',combined)
                            if match: probe=match.group(); probes[label]=probe
                            tail=combined[-149:]
            require(token is not None and seq_len>0 and probe, f'Empty reference or no probe: {path}')
            require({'sequence_count':count,'bases':bases}==s['fasta_expected'], f'FASTA inventory mismatch: {path}')
            stats.write(f'{label}\t{count}\t{bases}\n'); expected[label]={'sequences':count,'bases':bases}
    with (work/'reads.fasta').open('x') as f:
        for label,probe in probes.items(): f.write(f'>{label}\n{probe}\n')
    return seen,expected


def software_check(expected):
    command(['/opt/bb/bin/verify-aligners'])
    require(sys.executable=='/opt/bb/bin/python', f'Unexpected Python: {sys.executable}')
    actual={'python':'.'.join(map(str,sys.version_info[:3])), 'metaphlan':importlib.metadata.version('metaphlan'),
            'humann':importlib.metadata.version('humann')}
    import humann, metaphlan
    for mod in (humann,metaphlan):
        require(str(mod.__file__).startswith('/opt/bb/lib/python3.12/site-packages/'),f'Wrong module path: {mod.__file__}')
    for name,args,pattern in [('bowtie2',['bowtie2','--version'],r'version (\d+\.\d+\.\d+)'),('diamond',['diamond','version'],r'version (\d+\.\d+\.\d+)'),('glpk',['glpsol','--version'],r'GLPSOL.*? (\d+\.\d+)')]:
        out=subprocess.check_output(['/opt/bb/bin/'+args[0],*args[1:]],text=True,stderr=subprocess.STDOUT)
        match=re.search(pattern,out); require(match, f'Cannot parse {name} version: {out}'); actual[name]=match.group(1)
    actual['perl']=subprocess.check_output(['/opt/bb/bin/perl','-MConfig','-e','print $Config{version}'],text=True)
    require(actual==expected,f'Software version mismatch: {actual} vs {expected}')
    return actual


def build_inside(name, lock_sha, container_sha, threads):
    stage=Path('/stage'); work=stage/'build-work'; data=work/'data'; sources=stage/'sources'
    lock,sha=load_lock(Path('/lock/v1.yaml'),'v1'); require(sha==lock_sha,'Reference lock changed')
    spec=lock['components'][name]; actual=software_check(lock['software']); details={}
    data.mkdir()
    if name=='host':
        seen,details=make_host(sources,spec,work,data); prefix=data/'human_combined'
        command(['/opt/bb/bin/bowtie2-build',*spec['index']['args'],'--threads',threads,work/'combined.fasta',prefix],work/'bowtie2-build.log')
        command(['/opt/bb/bin/bowtie2-inspect','-n',prefix],work/'index-names.txt')
        require(set((work/'index-names.txt').read_text().splitlines())==seen,'Host index sequence inventory differs')
        command(['/opt/bb/bin/bowtie2','--very-sensitive-local','--seed','0','--threads',threads,'-x',prefix,'-f','-U',work/'reads.fasta','-S',work/'reads.sam'],work/'alignment.log')
        mapped={}
        with (work/'reads.sam').open() as f:
            for line in f:
                if line.startswith('@'): continue
                row=line.split('\t')
                if not int(row[1])&4: mapped[row[0]]=row[2]
        require(set(mapped)==set(spec['index']['reference_order']) and mapped['PhiX174'].startswith('PhiX174|') and all(mapped[k].startswith(('GRCh38|','CHM13v2|')) for k in ('GRCh38','CHM13v2')), f'Host probe alignment failed: {mapped}')
        details['mapped_probes']=mapped
    else:
        entries={}
        for s in spec['sources']:
            entries.update(extract_archive(sources/s['name'],data,s['archive_members']))
        # Generated VSG.fna is checked below, not part of the audited archives.
        original_spec=dict(spec,required=[p for p in spec['required'] if not p.endswith('_VSG.fna')])
        check_layout(name,original_spec,entries); details['archive_members']=len(entries)
        if name=='metaphlan':
            ver=spec['version']; (data/'mpa_latest').write_text(ver+'\n')
            with bz2.open(data/(ver+'_VSG.fna.bz2'),'rb') as src,(data/(ver+'_VSG.fna')).open('xb') as dst:
                shutil.copyfileobj(src,dst,BLOCK)
            command(['/opt/bb/bin/bowtie2-inspect','-s',data/ver],work/'index-summary.txt')
            require((work/'index-summary.txt').stat().st_size>0,'Empty MetaPhlAn index summary')
            require(abs((data/(ver+'.1.bt2l')).stat().st_size-(data/(ver+'.rev.1.bt2l')).stat().st_size)<=1000,'MetaPhlAn forward/reverse index size mismatch')
            (work/'marker-read.fa').write_text('>marker_probe\n'+marker_probe(data/(ver+'_SGB.fna.bz2'))+'\n')
            command(['/opt/bb/bin/bowtie2','--very-sensitive','--threads',threads,'-x',data/ver,'-f','-U',work/'marker-read.fa','-S',work/'marker.sam'],work/'marker-alignment.log')
            with (work/'marker.sam').open() as f:
                hits=[r.split('\t')[2] for r in f if not r.startswith('@') and not int(r.split('\t')[1])&4]
            require(hits,'No MetaPhlAn marker probe alignment'); details['marker_probe_hits']=hits
            # Pickle is executable: only load after trusted upstream MD5 AND pinned SHA verification on host.
            with bz2.open(data/(ver+'.pkl'),'rb') as f: db=pickle.load(f)
            require(isinstance(db,dict) and db.get('markers') and db.get('taxonomy'),'Invalid MetaPhlAn metadata')
            details['markers']=len(db['markers']); details['taxonomy_entries']=len(db['taxonomy'])
        elif name=='chocophlan':
            for p in data.iterdir(): checked_compressed(p,lambda b:b.startswith(b'>'))
        elif name=='uniref90':
            command(['/opt/bb/bin/diamond','dbinfo','--db',data/spec['required'][0]],work/'diamond-dbinfo.txt')
            details['diamond_dbinfo']=(work/'diamond-dbinfo.txt').read_text()[:8000]
            require(details['diamond_dbinfo'].strip(),'Empty DIAMOND dbinfo')
        elif name=='utility_mapping':
            for p in data.iterdir():
                require(p.suffix in ('.gz','.bz2'),f'Unexpected mapping format: {p}')
                checked_compressed(p,lambda b:bool(b.strip()) and (p.name not in spec['required'] or b'\t' in b))
        else: raise DatabaseError(f'Unknown builder: {name}')
    files=inspect_tree(data)
    require(set(spec['required'])<=set(files) and all(s.st_size>0 for s in files.values()),'Final data inventory incomplete')
    # Record hashes before promotion so interrupted publication can be checked, not blindly adopted.
    report={'component':name,'lock_sha256':lock_sha,'software':actual,'container_sha256':container_sha,
            'checks':dict.fromkeys(spec['validation_checks'],True),'details':details,
            'data_sha256':{f:hash_file(data/f) for f in files}}
    atomic_json(work/'validation.json',report)


def publish_data(stage, report, name, sha, image_sha):
    work=stage/'build-work'; data=stage/'data'
    require(report['component']==name and report['lock_sha256']==sha and report['container_sha256']==image_sha,'Staged validation identity mismatch')
    if present(work/'data'):
        require(not present(data) or not any(data.iterdir()),'Conflicting staged data')
        if present(data): data.rmdir()
        os.rename(work/'data',data); sync_dir(stage)
    actual=inspect_tree(data)
    require(set(actual)==set(report['data_sha256']) and all(hash_file(data/f)==h for f,h in report['data_sha256'].items()),'Generated data checksum mismatch; preserve stage')
    atomic_json(stage/'validation.json',report)
    # Only the explicitly owned scratch tree, never a published bundle.
    if present(work): shutil.rmtree(work)
    sync_dir(stage)


def host_main(a):
    m=Manager(a.db_root,a.db_version); name=os.environ['REFERENCE_COMPONENT']; stage=Path(os.environ['REFERENCE_STAGE'])
    require(stage==m.stage(name) and os.environ['REFERENCE_LOCK_SHA256']==m.fingerprint and os.environ['REFERENCE_VERSION']==m.version,'Builder not invoked for expected manager stage')
    require(read_json(stage/'stage.json')[0]==m.stage_identity(name),'Invalid stage identity')
    image=Path(a.image); require(image.is_absolute() and '@' not in str(image),'Unsafe SIF path')
    image_sha=hash_file(image); expected=Path(str(image)+'.sha256').read_text().split()[0]
    require(image_sha==expected,'SIF checksum mismatch')
    if getattr(a,'require_acquired',False):
        adopt_production_sources(m, name, stage)
    else:
        acquire(m,name,stage)
    work=stage/'build-work'; owner=m.stage_identity(name)|{'container_sha256':image_sha}
    if present(work):
        directory(work); require(read_json(work/'owner.json')[0]==owner,'Unrecognized build scratch; inspect manually')
        if present(work/'validation.json'):
            publish_data(stage,read_json(work/'validation.json')[0],name,m.fingerprint,image_sha); return
        require(not any((stage/'data').iterdir()),'Unexpected staged data; inspect manually')
        # Interrupted extraction/index work is restartable; only discard recognized generated scratch.
        shutil.rmtree(work)
    if present(stage/'validation.json'):
        publish_data(stage,read_json(stage/'validation.json')[0],name,m.fingerprint,image_sha); return
    require(not any((stage/'data').iterdir()),'Unrecognized staged data; inspect manually')
    work.mkdir(); atomic_json(work/'owner.json',owner)
    lock=HERE.parent/'conf'/'references'
    command(['apptainer','exec','--cleanenv','--no-home','--pwd','/stage/build-work',
             '--bind',f'{stage}:/stage:rw','--bind',f'{HERE}:/code:ro','--bind',f'{lock}:/lock:ro',image,
             '/opt/bb/bin/python','-s','/code/reference_component_builder.py','--inside',name,m.fingerprint,image_sha,str(a.threads)])
    publish_data(stage,read_json(work/'validation.json')[0],name,m.fingerprint,image_sha)


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--inside',nargs=4); p.add_argument('--db-root'); p.add_argument('--db-version',default='v1'); p.add_argument('--image'); p.add_argument('--threads',type=int,default=2); p.add_argument('--acquire-component'); p.add_argument('--require-acquired',action='store_true'); a=p.parse_args()
    try:
        if a.inside: build_inside(*a.inside)
        elif a.acquire_component:
            require(a.db_root, 'Missing DB_ROOT'); print(json.dumps(production_acquire(Manager(a.db_root,a.db_version), a.acquire_component),sort_keys=True))
        else:
            require(a.db_root and a.image and a.threads>0,'Missing builder arguments'); host_main(a)
        return 0
    except (DatabaseError,OSError,ValueError,KeyError,EOFError,tarfile.TarError,subprocess.CalledProcessError) as e:
        print(f'ERROR: {e}',file=sys.stderr); return 2

if __name__=='__main__': sys.exit(main())
