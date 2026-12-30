#!/usr/bin/env python3
"""Create an independent project scaffold without inspecting any installation.

No shell configuration is sourced, no external tools are invoked, and no
reference, container, raw input or legacy site configuration is accessed.
The destination must be new or empty. Existing files are never overwritten.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys

ALPINE = Path(__file__).absolute().parents[1]
TEMPLATES = {
    'site.env': 'site.env.example',
    'resources.json': 'resources-benchmark.json',
    'preprocessing.json': 'preprocessing-pilot.json',
    'profiling.yaml': 'functional-pilot.yaml',
    'CONFIGURATION.md': 'project-configuration.md',
}


def project_path(value):
    # Keep logical Alpine aliases for tools. Resolve only to check overlap.
    value = os.fspath(value)
    if not os.path.isabs(value):
        cwd = os.environ.get('PWD', '')
        if not os.path.isabs(cwd) or not os.path.isdir(cwd) or not os.path.samefile(cwd, '.'):
            cwd = os.getcwd()
        value = os.path.join(cwd, value)
    value = os.path.normpath(value)
    if (value == '/' or value.startswith('//') or
            not re.fullmatch(r'/[A-Za-z0-9_./-]+', value)):
        raise ValueError('Use an absolute, normalized @-free project path')
    return Path(value)


def write_new(path, content):
    # Exclusive creation, even if a concurrent initializer or a symlink exists.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(content)


def initialize(destination, alpine=ALPINE):
    root = project_path(destination)
    alpine = Path(alpine)
    repo = alpine.parent.resolve()
    resolved = root.resolve()
    if resolved == repo or repo in resolved.parents or resolved in repo.parents:
        raise ValueError('Project must be separate from the software repository')
    if not root.parent.is_dir():
        raise ValueError('Project parent directory must already exist')
    # Read only shipped templates, before creating anything. Do not consult
    # alpine/site.env or any configuration supplied by the shell environment.
    payloads = {name: (alpine / 'conf' / source).read_bytes()
                for name, source in TEMPLATES.items()}
    readme = (alpine / 'conf' / 'project-README.md').read_bytes()
    if root.is_symlink():
        raise ValueError('Project directory itself must not be a symlink')
    if root.exists():
        if not root.is_dir() or any(root.iterdir()):
            raise ValueError('Project destination must be new or empty; nothing overwritten')
    else:
        root.mkdir(mode=0o700)
    # config is created first and exclusively, including for an existing empty
    # root. On interruption leave partial evidence; never recursively delete.
    (root / 'config').mkdir(mode=0o700)
    (root / 'samplesheets').mkdir(mode=0o700)
    (root / 'runs').mkdir(mode=0o700)
    for name, content in payloads.items():
        write_new(root / 'config' / name, content)
    write_new(root / 'README.md', readme)
    # Marker written last, so incomplete scaffolds are not recognized as ready.
    write_new(root / 'project.json', (json.dumps({'schema_version': 1}, indent=2) + '\n').encode())
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', help='New or empty project directory')
    args = parser.parse_args()
    try:
        root = initialize(args.project)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2
    print(f'Project initialized: {root}')
    print('Edit config/site.env and consult config/CONFIGURATION.md.')
    print('Project execution is not enabled by this initializer alone.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
