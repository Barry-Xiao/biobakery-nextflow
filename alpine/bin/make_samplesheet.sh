#!/usr/bin/env bash
# Compatibility entry point for the Alpine sample sheet generator.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd -L)
if (( $# < 2 || $# > 3 )); then
    echo 'Usage: make_samplesheet.sh FOLDER PE|SE [OUTPUT.csv]' >&2
    exit 2
fi
exec python3 "$here/generate_samplesheet.py" --reads-dir "$1" --read-type "$2" --output "${3:-samplesheet.csv}"
