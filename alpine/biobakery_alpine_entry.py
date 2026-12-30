"""Installed console entry point; execute the existing CLI without duplication."""
import os
from pathlib import Path
import re
import sys


def checkout_alpine(module_file):
    # Editable import machinery may preserve a logical alias or may give us
    # the canonical path. Never resolve a usable alias into an @ path.
    alpine = Path(os.path.abspath(module_file)).parent
    candidates = [alpine]
    # CURC ACCESS aliases can map /.../name@xsede.org to /.../.xsede.org/name.
    # A candidate is usable ONLY if the filesystem verifies the same checkout.
    parts = []
    for part in alpine.parts:
        match = re.fullmatch(r'([A-Za-z0-9_.-]+)@xsede\.org', part)
        parts.extend(('.xsede.org', match.group(1)) if match else (part,))
    candidates.append(Path(*parts))
    for path in candidates:
        if not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(path)):
            continue
        try:
            if (path.samefile(alpine) and (path.parent / '.git').exists()
                    and (path / 'biobakery-alpine').is_file()
                    and (path / 'bin/project_cli.py').is_file()
                    and (path.parent / 'main.nf').is_file()):
                return path
        except OSError:
            continue
    raise ValueError('Cannot locate the editable workflow checkout through a verified '
                     'absolute @-free Alpine path. Reinstall from the checkout using '
                     'python -m pip install -e .; keep the checkout available.')


def main():
    try:
        path = checkout_alpine(__file__)
        # Reuse the tested Bash wrapper and its Python isolation, umask,
        # argument handling, error codes and workflow revision reporting.
        os.execv('/bin/bash', ['bash', str(path / 'biobakery-alpine'), *sys.argv[1:]])
    except (OSError, ValueError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2
