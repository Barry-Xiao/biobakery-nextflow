"""Private synthetic fixture directories with safe lexical paths on Alpine."""
import os
import tempfile


def safe_temporary_directory():
    """Prefer a safe configured temp root; never resolve an Alpine alias."""
    candidates = []
    try:
        candidates.append(tempfile.gettempdir())
    except OSError:
        pass
    candidates.extend(('/tmp', '/var/tmp'))
    errors = []
    for root in dict.fromkeys(candidates):
        if (not os.path.isabs(root) or os.path.normpath(root) != root
                or root == '/' or root.startswith('//')
                or any(c in root for c in '@,:')
                or any(c.isspace() for c in root)):
            errors.append(f'{root!r}: unsafe fixture parent')
            continue
        try:
            return tempfile.TemporaryDirectory(prefix='bb-test-', dir=root)
        except OSError as exc:
            errors.append(f'{root!r}: {exc}')
    raise RuntimeError('No writable @-free temporary directory for tests. '
                       'Set TMPDIR to a verified safe absolute path. '
                       + '; '.join(errors))
