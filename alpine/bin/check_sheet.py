#!/usr/bin/env python3
"""Validate native CSV structure and local path assignments; not FASTQ integrity."""
import csv, re, sys
from pathlib import Path

def validate(path):
    seen, files = set(), set()
    with open(path, newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or not {'sample','read_1'}.issubset(reader.fieldnames):
            raise ValueError('Expected sample and read_1 columns')
        for line, row in enumerate(reader, 2):
            if None in row: raise ValueError(f'Extra CSV fields at line {line}')
            sample = row.get('sample') or ''
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', sample) or sample in seen:
                raise ValueError(f'Invalid or duplicate sample at line {line}: {sample}')
            seen.add(sample)
            if (row.get('assay') or 'mgx') != 'mgx': raise ValueError(f'Not MGX: {sample}')
            for key in ('read_1','read_2'):
                raw = row.get(key) or ''
                if not raw and key == 'read_2': continue
                p = Path(raw)
                if not raw or not p.is_absolute() or not p.is_file() or p.stat().st_size == 0:
                    raise ValueError(f'{sample}: invalid {key}: {raw}')
                resolved = p.resolve()
                if resolved in files: raise ValueError(f'FASTQ reused: {p}')
                files.add(resolved)
    if not seen: raise ValueError('No samples')
    return len(seen)

if __name__ == '__main__':
    try: print(f'{validate(sys.argv[1])} samples: manifest/path validation passed')
    except (ValueError, OSError, IndexError) as e: sys.exit(str(e))
