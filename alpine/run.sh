#!/usr/bin/env bash
# v0.1: explicitly gated smoke test. No production processing until integration validated.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
[[ $# -ge 2 && "$2" == --smoke && $# -le 3 ]] || { echo 'Usage: bash alpine/run.sh SAMPLE.csv --smoke [--resume] (host-depleted toy reads only)' >&2; exit 2; }
[[ $# == 2 || "$3" == --resume ]] || exit 2
sheet=$(realpath "$1")
[[ -f "$here/site.env" ]] || { echo 'Copy conf/site.env.example to alpine/site.env and edit' >&2; exit 1; }
set -a; source "$here/site.env"; set +a
: "${SLURM_ACCOUNT:?}" "${RUN_ROOT:?}" "${PROFILE_SIF:?}" "${NEXTFLOW_BIN:?}"
[[ "$SLURM_ACCOUNT" != CHANGE_ME && "$RUN_ROOT" = /* ]] || exit 1
python3 "$here/bin/check_sheet.py" "$sheet"
for p in "$PROFILE_SIF" "$METAPHLAN_DB" "$CHOCO_DB" "$UNIREF_DB" "$UTILITY_DB"; do [[ -e "$p" ]] || { echo "Missing $p" >&2; exit 1; }; done
command -v "$NEXTFLOW_BIN" >/dev/null
command -v sbatch >/dev/null
# Use manifest content hash to isolate datasets. File identity within Nextflow still matters.
key=$(sha256sum "$sheet" | cut -c1-16)
run="$RUN_ROOT/smoke-$key"
mkdir -p "$run/logs"
if [[ -e "$run/samplesheet.csv" ]]; then
    cmp -s "$sheet" "$run/samplesheet.csv" || exit 1
    [[ ${3:-} == --resume ]] || { echo 'Run already exists; use --resume after checking squeue' >&2; exit 1; }
else
    [[ ${3:-} != --resume ]] || { echo 'No existing run to resume' >&2; exit 1; }
    cp "$sheet" "$run/samplesheet.csv"
fi
sbatch --parsable --job-name=bb_smoke --partition="$SLURM_PARTITION" --qos="$SLURM_LONG_QOS" --account="$SLURM_ACCOUNT" --nodes=1 --ntasks=1 --cpus-per-task="$CONTROLLER_CPUS" --mem="$CONTROLLER_MEM" --time="$CONTROLLER_TIME" --output="$run/logs/controller-%j.out" --error="$run/logs/controller-%j.err" "$here/bin/controller.sh" "$here" "$run" "${3:-}"
printf 'Run directory: %s\n' "$run"
