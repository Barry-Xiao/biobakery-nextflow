#!/usr/bin/env python3
"""Select full-depth benchmark samples without reading or modifying FASTQs."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import random
import sys
import tempfile

from generate_samplesheet import FIELDS, validate_id, validate_output_location, write_sheet
from launcher_preflight import safe_path, PreflightError


def contains(root, path):
    root, path = root.resolve(strict=True), path.resolve(strict=True)
    return any(p.samefile(root) for p in (path, *path.parents))


def inventory(sheet, root):
    rows, sizes, seen, identities = [], {}, set(), set()
    with sheet.open(newline='', encoding='utf-8-sig') as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != list(FIELDS):
            raise ValueError('Expected native sample,assay,read_1,read_2 header')
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError('Malformed sample sheet row')
            sample = row['sample']
            validate_id(sample)
            if sample in seen or row['assay'] != 'mgx':
                raise ValueError(f'Duplicate sample or non-MGX assay: {sample}')
            seen.add(sample)
            size = 0
            for key in ('read_1', 'read_2'):
                if key == 'read_2' and not row[key]:
                    continue
                path = safe_path(row[key], key)
                if not path.is_file() or not os.access(path, os.R_OK):
                    raise ValueError(f'Missing or unreadable input: {path}')
                if not contains(root, path):
                    raise ValueError(f'Input outside --reads-root: {path}')
                st = path.stat()
                identity = st.st_dev, st.st_ino
                if not st.st_size or identity in identities:
                    raise ValueError(f'Empty or reused FASTQ: {path}')
                identities.add(identity)
                size += st.st_size
            rows.append(row)
            sizes[sample] = size
    if not rows:
        raise ValueError('Empty sample sheet')
    return rows, sizes


def read_depth(path, names, metric):
    values = {}
    with path.open(newline='', encoding='utf-8-sig') as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ['sample', metric]:
            raise ValueError(f'Depth CSV must have sample,{metric} header')
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError('Malformed depth CSV row')
            sample = row['sample']
            if sample in values or sample not in names:
                raise ValueError(f'Duplicate or unknown depth sample: {sample}')
            value = int(row[metric])
            if value <= 0:
                raise ValueError(f'Nonpositive depth: {sample}')
            values[sample] = value
    if set(values) != set(names):
        raise ValueError('Depth CSV must cover every sample exactly once')
    return values


def select(values, n, strategy, seed):
    ranked = sorted(values, key=lambda s: (values[s], s))
    total = len(ranked)
    if not 1 <= n <= total:
        raise ValueError(f'--n-samples must be between 1 and {total}')
    if strategy == 'random':
        chosen = random.Random(seed).sample(ranked, n)
        reasons = {s: 'seeded_random' for s in chosen}
    elif strategy in ('largest', 'smallest'):
        chosen = ranked[-n:] if strategy == 'largest' else ranked[:n]
        reasons = {s: strategy for s in chosen}
    else:
        # Five default targets were agreed for the initial full-depth pilot.
        # General N spans P10 to maximum, with unique nearest feasible ranks.
        targets = ([1.0] if n == 1 else [0.1, 0.5, 0.75, 0.9, 1.0] if n == 5
                   else [0.1 + 0.9 * i / (n - 1) for i in range(n)])
        reasons = {}
        previous = -1
        for i, p in enumerate(targets):
            idx = round(p * (total - 1))
            idx = max(previous + 1, min(idx, total - n + i))
            reasons[ranked[idx]] = f'target_P{100*p:.6g}'
            previous = idx
    return ranked, reasons


def write_report(path, payload):
    fd, temp = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(payload, stream, indent=2, sort_keys=True)
            stream.write('\n')
        os.link(temp, path)
    finally:
        os.unlink(temp)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--reads-root', required=True, type=Path,
                   help='Root containing all raw inputs; outputs must be outside it')
    p.add_argument('--n-samples', type=int, default=5)
    p.add_argument('--strategy', choices=['depth', 'random', 'largest', 'smallest'], default='depth')
    p.add_argument('--seed', type=int, default=42)
    p.add_argument('--depth-csv', type=Path, help='Optional complete sample,raw_reads or sample,raw_bases CSV')
    p.add_argument('--metric', choices=['raw_reads', 'raw_bases'], default='raw_reads')
    args = p.parse_args(argv)
    try:
        sheet, out, root = [Path(os.path.abspath(x)) for x in (args.input, args.output, args.reads_root)]
        if not root.is_dir() or root == Path('/'):
            raise ValueError('Specify a dedicated raw-input directory')
        if out.suffix.lower() != '.csv':
            raise ValueError('Output must end in .csv')
        report = out.with_suffix('.selection.json')
        for path in (out, report):
            validate_output_location(root, path)
            if os.path.lexists(path):
                raise ValueError(f'Refusing to overwrite existing output: {path}')
        rows, sizes = inventory(sheet, root)
        values = read_depth(args.depth_csv, sizes, args.metric) if args.depth_csv else sizes
        metric = args.metric if args.depth_csv else 'compressed_fastq_bytes'
        ranked, reasons = select(values, args.n_samples, args.strategy, args.seed)
        selected = [r for r in rows if r['sample'] in reasons]
        payload = {'schema_version': 1, 'input': str(sheet),
                   'input_sha256': hashlib.sha256(sheet.read_bytes()).hexdigest(),
                   'depth_metric': metric, 'strategy': args.strategy, 'seed': args.seed,
                   'cohort_size': len(rows), 'selected_count': len(selected),
                   'selected_sample_order': [r['sample'] for r in selected],
                   'inventory': [{'sample': s, 'rank': i, 'depth': values[s],
                                  'compressed_fastq_bytes': sizes[s], 'selected': s in reasons,
                                  'reason': reasons.get(s)} for i, s in enumerate(ranked, 1)]}
        # Recheck location before publication. Each file is exclusive and atomic.
        for path in (out, report):
            validate_output_location(root, path)
        write_report(report, payload)
        try:
            write_sheet(out, selected)
        except Exception:
            # Preserve the report rather than deleting a path that may have changed.
            print(f'Partial selection report retained: {report}', file=sys.stderr)
            raise
        print(f'PILOT_SAMPLES_SELECTED {len(selected)}/{len(rows)} ({metric})')
        print(f'Sheet: {out}\nReport: {report}')
        for row in selected:
            s = row['sample']
            print(f'{s}\t{values[s]}\t{reasons[s]}')
        return 0
    except (ValueError, OSError, PreflightError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
