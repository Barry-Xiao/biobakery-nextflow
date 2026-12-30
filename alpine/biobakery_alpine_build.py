"""PEP 517/660 backend: install the CLI against a live Git checkout only.

A standalone wheel needs a different, validated workflow resource and
provenance model. Do not accidentally publish a wheel lacking the engine.
"""
from setuptools import build_meta

get_requires_for_build_editable = build_meta.get_requires_for_build_editable
prepare_metadata_for_build_editable = build_meta.prepare_metadata_for_build_editable
build_editable = build_meta.build_editable


def _unsupported(*args, **kwargs):
    raise RuntimeError('This development release requires an editable Git checkout: '
                       'python -m pip install -e . (standalone packaging is not yet supported)')


get_requires_for_build_wheel = _unsupported
prepare_metadata_for_build_wheel = _unsupported
build_wheel = _unsupported
get_requires_for_build_sdist = _unsupported
build_sdist = _unsupported
