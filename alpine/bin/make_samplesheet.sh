#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
folder=${1:?Usage: make_samplesheet.sh FOLDER PE|SE [OUTPUT.csv]}
case "${2:-}" in PE|pe) layout=paired;; SE|se) layout=single;; *) echo 'Specify PE or SE' >&2; exit 2;; esac
out=${3:-samplesheet.csv}
[[ ! -e "$out" ]] || { echo "Refusing to overwrite $out" >&2; exit 1; }
python3 "$root/bin/build_samplesheet.py" --reads-dir "$(realpath "$folder")" --layout "$layout" --assay mgx --output "$out"
python3 "$root/alpine/bin/check_sheet.py" "$out"
