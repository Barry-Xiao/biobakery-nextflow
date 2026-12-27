#!/usr/bin/env python3
"""Generate a local MGX samplesheet for bioBakery Nextflow (Python 3.9+).

Examples:
  python3 generate_samplesheet.py --reads-dir /path/reads --read-type paired --output samplesheet.csv
  python3 generate_samplesheet.py --reads-dir /path/reads --read-type single --output samplesheet.csv

One FASTQ per single-end sample or one R1/R2 pair per paired-end sample.
Use a directory containing only the intended FASTQs. No lane merging or FASTQ
content validation is performed. Input files are never modified. The output
CSV and its temporary file must be outside the input directory tree.
"""
import argparse
import csv
import os
from pathlib import Path
import re
import sys
import tempfile

FIELDS = ('sample', 'assay', 'read_1', 'read_2')
SUFFIX = re.compile(r'\.(?:fastq|fq)\.gz$', re.IGNORECASE)
PAIR = r'(?P<sample>.+)_(?:R)?(?P<mate>[12])(?:_001)?(?i:\.(?:fastq|fq)\.gz)'
SAFE_SAMPLE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*')
LANE = re.compile(r'(?P<base>.+)_L(?P<lane>\d{3})$')


def absolute(path):
    # Do not resolve symlinks: Alpine's @-free aliases must stay in the CSV.
    return Path(os.path.abspath(os.path.expanduser(str(path))))


def discover(folder, recursive):
    if not folder.is_dir():
        raise ValueError(f'Not a directory: {folder}')
    paths = folder.rglob('*') if recursive else folder.iterdir()
    reads, identities = [], {}
    for path in sorted(paths):
        if not SUFFIX.search(path.name):
            continue
        if not path.is_file() or not os.access(path, os.R_OK):
            raise ValueError(f'Missing, unreadable or non-regular FASTQ: {path}')
        info = path.stat()
        if not info.st_size:
            raise ValueError(f'Empty FASTQ: {path}')
        identity = (info.st_dev, info.st_ino)
        if identity in identities:
            raise ValueError(f'Same FASTQ found twice: {identities[identity]} and {path}')
        identities[identity] = path
        if str(path) != str(path).strip() or '\n' in str(path) or '\r' in str(path):
            raise ValueError(f'Invalid whitespace in FASTQ path: {path!r}')
        reads.append(path)
    if not reads:
        raise ValueError(f'No .fastq.gz or .fq.gz files found in {folder}')
    return reads


def validate_id(sample):
    if not SAFE_SAMPLE.fullmatch(sample):
        raise ValueError(f'Invalid sample ID {sample!r}; use letters, numbers, dot, dash or underscore, starting with a letter or number')


def build_rows(reads, layout, matcher):
    groups = {}
    pairlike = {}
    lane_groups = {}
    for path in reads:
        match = matcher.fullmatch(path.name)
        if layout == 'paired':
            if not match:
                raise ValueError(f'Unrecognized paired-end filename: {path.name}; use --pair-regex if needed')
            sample, mate = match.group('sample', 'mate')
            if mate not in ('1', '2') or not sample:
                raise ValueError(f'Invalid sample or mate captured for {path.name}')
        else:
            sample, mate = SUFFIX.sub('', path.name), '1'
            # Do not accidentally treat both mates of an obvious pair as samples.
            if match:
                name, number = match.group('sample', 'mate')
                if name and number in ('1', '2'):
                    pairlike.setdefault(name, set()).add(number)
        validate_id(sample)
        slot = groups.setdefault(sample, {})
        if mate in slot:
            raise ValueError(f'Duplicate sample/read_{mate}: {slot[mate]} and {path}')
        slot[mate] = path
        # Recognize standard lane suffixes, including in single-end R1 names.
        lane_candidate = sample if layout == 'paired' or not match else match.group('sample')
        lane = LANE.fullmatch(lane_candidate or '')
        if lane:
            lane_groups.setdefault(lane.group('base'), set()).add(lane.group('lane'))
    if layout == 'single':
        paired = sorted(name for name, mates in pairlike.items() if mates == {'1', '2'})
        if paired:
            raise ValueError('Both mates found in single-end mode for: ' + ', '.join(paired[:10]) + '; use paired mode or supply only the intended single-end reads')
    multi = sorted(base for base, lanes in lane_groups.items() if len(lanes) > 1)
    if multi:
        raise ValueError('Multiple sequencing lanes detected for: ' + ', '.join(multi[:10]) + '; merge lanes separately before making the sheet')
    rows = []
    for sample, mates in sorted(groups.items()):
        if layout == 'paired' and set(mates) != {'1', '2'}:
            missing = '2' if '1' in mates else '1'
            raise ValueError(f'Sample {sample!r} is missing read_{missing}')
        rows.append(dict(sample=sample, assay='mgx', read_1=str(mates['1']),
                         read_2=str(mates['2']) if '2' in mates else ''))
    return rows


def validate_output_location(folder, output):
    """Reject writes into the raw directory tree, including symlink aliases.

    Resolve only for this safety check; keep the supplied absolute paths in
    the CSV. Check existing ancestor identities for alternate path aliases.
    """
    if not folder.is_dir():
        raise ValueError(f'Not a directory: {folder}')
    if not output.parent.is_dir():
        raise ValueError(f'Output parent directory does not exist: {output.parent}')
    raw = folder.resolve(strict=True)
    parent = output.parent.resolve(strict=True)
    if (output.is_relative_to(folder) or parent.is_relative_to(raw)
            or any(folder.samefile(ancestor) for ancestor in (parent, *parent.parents))):
        raise ValueError(f'Output must be outside the raw-data directory tree: {output}')


def write_sheet(output, rows):
    if os.path.lexists(output):
        raise ValueError(f'Refusing to overwrite existing output: {output}')
    if not output.parent.is_dir():
        raise ValueError(f'Output parent directory does not exist: {output.parent}')
    # Publish atomically without overwriting even if another writer races us.
    fd, temp = tempfile.mkstemp(prefix=f'.{output.name}.', dir=output.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)
        os.link(temp, output)
    finally:
        os.unlink(temp)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--reads-dir', required=True, type=Path)
    parser.add_argument('--read-type', '--layout', required=True, type=str.lower,
                        choices=['paired', 'single', 'pe', 'se'])
    parser.add_argument('--output', type=Path, default=Path('samplesheet.csv'),
                        help='CSV path outside the raw-data directory tree')
    parser.add_argument('--recursive', action='store_true', help='Also scan child directories')
    parser.add_argument('--pair-regex', default=PAIR,
                        help='Full filename regex with named groups sample and mate (1 or 2)')
    args = parser.parse_args(argv)
    layout = {'pe': 'paired', 'se': 'single'}.get(args.read_type, args.read_type)
    try:
        folder, output = absolute(args.reads_dir), absolute(args.output)
        if output.suffix.lower() != '.csv':
            raise ValueError('Output must end in .csv')
        if os.path.lexists(output):
            raise ValueError(f'Refusing to overwrite existing output: {output}')
        validate_output_location(folder, output)
        matcher = re.compile(args.pair_regex)
        if not {'sample', 'mate'}.issubset(matcher.groupindex):
            raise ValueError('--pair-regex must define named groups sample and mate')
        reads = discover(folder, args.recursive)
        rows = build_rows(reads, layout, matcher)
        validate_output_location(folder, output)
        write_sheet(output, rows)
        print(f'Read type: {layout}\nSamples: {len(rows)}\nFASTQ files: {len(reads)}\nOutput: {output}')
        if any('@' in str(path) for path in reads) or '@' in str(output):
            print('WARNING: Paths contain @; on Alpine prefer a verified @-free absolute alias.', file=sys.stderr)
        print('SAMPLESHEET_GENERATED (paths checked; FASTQ contents not checked)')
        return 0
    except (ValueError, OSError, re.error) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
