#!/usr/bin/env bash
# 006C-1: explicit preflight gate. No job submission or sample processing yet.
set -euo pipefail
umask 077
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 2; }
usage() {
    echo 'Usage: bash /absolute/@-free-alias/repo/alpine/run.sh --input SAMPLE.csv --preflight-only'
    echo '006C-1 only inspects readiness. Job submission and smoke analysis remain gated until 006C-2.'
}
if [[ $# == 1 && ( $1 == --help || $1 == -h ) ]]; then usage; exit 0; fi
sheet=; preflight=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --input) [[ $# -ge 2 && -z $sheet && $2 != --* ]] || fail 'Supply one --input SAMPLE.csv'; sheet=$2; shift 2;;
        --preflight-only) [[ $preflight == 0 ]] || fail 'Duplicate --preflight-only'; preflight=1; shift;;
        *) usage >&2; fail "Unsupported argument: $1";;
    esac
done
[[ -n $sheet && $preflight == 1 ]] || { usage >&2; fail 'Explicit preflight-only mode required'; }
# Preserve the logical @-free Alpine alias. Never use realpath on tool paths.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -L)
[[ $here =~ ^/[A-Za-z0-9_./-]+$ ]] || fail 'Invoke the launcher through a verified absolute @-free Alpine alias'
[[ $sheet = /* ]] || sheet="$(pwd -L)/$sheet"
[[ -f $here/site.env ]] || fail "Copy $here/conf/site.env.example to $here/site.env and configure it; automatic setup is not implemented"
# site.env is trusted local shell configuration, not arbitrary user input.
set -a; source "$here/site.env" >&2; set +a
export DB_VERSION=${DB_VERSION:-v1}
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
command -v python3 >/dev/null || fail 'Host Python >=3.9 required'
# No DB writes, even when absent; retain manager error and exit status.
plan=$(python3 -s "$here/bin/launcher_preflight.py" --alpine-dir "$here" --input "$sheet")
# Validate actual host tools; do not submit any Slurm job. Isolate Nextflow's
# version check from persistent work/cache and from @-containing module defaults.
if ! type module >/dev/null 2>&1; then
    for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh; do
        if [[ -r $init ]]; then source "$init"; break; fi
    done
fi
type module >/dev/null 2>&1 || fail 'Environment modules unavailable'
module purge >&2
module load slurm/alpine >&2
module load "$NEXTFLOW_MODULE" >&2
command -v sbatch >/dev/null || fail 'Slurm sbatch unavailable'
command -v apptainer >/dev/null || fail 'Apptainer unavailable'
command -v "$NEXTFLOW_BIN" >/dev/null || fail 'Nextflow executable unavailable'
mkdir -p "$RUN_ROOT"
scratch=$(mktemp -d "$RUN_ROOT/.preflight.XXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
export NXF_VER=25.10.2 NXF_HOME="$scratch/nxf-home" NXF_TEMP="$scratch/nxf-temp" NXF_WORK="$scratch/work"
mkdir -p "$NXF_HOME" "$NXF_TEMP" "$NXF_WORK"
(cd "$scratch" && "$NEXTFLOW_BIN" -version) > "$scratch/nextflow.version.txt" 2>&1 || { cat "$scratch/nextflow.version.txt" >&2; fail 'Nextflow version check failed'; }
grep -Eq 'version 25\.10\.2([[:space:]]|$)' "$scratch/nextflow.version.txt" || { cat "$scratch/nextflow.version.txt" >&2; fail 'Unexpected Nextflow version'; }
cat "$scratch/nextflow.version.txt" >&2
apptainer --version >&2
printf '%s\n' "$plan"
echo 'LAUNCHER_PREFLIGHT_PASSED (no job submitted; no references changed; analysis gated)'
