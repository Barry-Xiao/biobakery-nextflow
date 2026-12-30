#!/usr/bin/env bash
# Internal project-mode launcher. Public CLI will dispatch here in 010A-2.
set -euo pipefail
umask 077
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 2; }
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -L)
[[ $here =~ ^/[A-Za-z0-9_./-]+$ ]] || fail 'Use a verified absolute @-free repository alias'
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
command -v python3 >/dev/null || fail 'Host Python >=3.9 required'
# The adapter captures all user-owned configuration once. Never source site.env.
# If host validation/submission fails, keep the unstarted snapshot as evidence.
run=$(python3 -s "$here/bin/project_run.py" "$@")
printf 'Analysis run directory: %s\n' "$run"
python3 -s "$here/bin/analysis_run.py" verify --alpine-dir "$here" --run "$run"
source "$run/settings.env"
mode=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["mode"])' "$run/run-identity.json")
[[ $mode == analysis || $mode == analysis_plan ]] || fail 'Unexpected project run mode'
if ! type module >/dev/null 2>&1; then
    for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh; do
        if [[ -r $init ]]; then source "$init"; break; fi
    done
fi
type module >/dev/null 2>&1 || fail 'Environment modules unavailable'
module purge >&2
module load slurm/alpine >&2
module load "$NEXTFLOW_MODULE" >&2
source "$run/settings.env"
command -v sbatch >/dev/null || fail 'Slurm sbatch unavailable'
command -v apptainer >/dev/null || fail 'Apptainer unavailable'
command -v "$NEXTFLOW_BIN" >/dev/null || fail 'Nextflow executable unavailable'
# Recheck captured paths/policy and SIF identities before any private runtime
# directory is created. A queued controller repeats these checks independently.
python3 -s "$here/bin/analysis_run.py" project-preflight --alpine-dir "$here" --run "$run" >/dev/null
python3 -s "$here/bin/analysis_run.py" qc-image-check --alpine-dir "$here" --run "$run"
scratch=$(mktemp -d "$RUN_ROOT/.preflight.XXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
source "$here/bin/runtime_env.sh"
bb_runtime_env "$scratch" || fail 'Unable to establish safe runtime paths'
(cd "$scratch" && "$NEXTFLOW_BIN" -version) > "$scratch/nextflow.version.txt" 2>&1 || { cat "$scratch/nextflow.version.txt" >&2; fail 'Nextflow version check failed'; }
grep -Eq 'version 25\.10\.2([[:space:]]|$)' "$scratch/nextflow.version.txt" || { cat "$scratch/nextflow.version.txt" >&2; fail 'Unexpected Nextflow version'; }
cat "$scratch/nextflow.version.txt" >&2
apptainer --version >&2
if [[ $mode == analysis_plan ]]; then
    action=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["action"])' "$run/initial-status.json")
    if [[ $action == reuse ]]; then
        python3 -s "$here/bin/analysis_run.py" ready --alpine-dir "$here" --run "$run" > "$run/ready-status.json"
        source "$run/binds.env"
        (cd "$scratch"; "$NEXTFLOW_BIN" -C "$run/resources-analysis.config" config -profile alpine_analysis -flat "${here%/alpine}") > "$run/provenance/nextflow-config.txt"
        (cd "$scratch"; "$NEXTFLOW_BIN" -C "$run/resources-preprocessing.config" config -flat "${here%/alpine}") > "$run/provenance/preprocessing-config.txt"
        (cd "$scratch"; "$NEXTFLOW_BIN" -C "$run/resources-functional_tables.config" config -flat "${here%/alpine}") > "$run/provenance/functional-tables-config.txt"
        for check in config-check qc-config-check functional-config-check; do
            python3 -s "$here/bin/analysis_run.py" "$check" --alpine-dir "$here" --run "$run"
        done
        echo 'ANALYSIS_PLAN_CONFIGS_PASSED (no tasks executed)'
    else
        echo 'ANALYSIS_PLAN_CONFIGS_DEFERRED (reference not ready; no preparation requested)'
    fi
    echo 'ANALYSIS_PLAN_ONLY_COMPLETED (no jobs submitted)'
    exit 0
fi
unset TMPDIR TEMP TMP NXF_HOME NXF_TEMP NXF_WORK APPTAINER_CACHEDIR APPTAINER_TMPDIR
echo 'FULL-DEPTH ANALYSIS: preliminary results; automatic verified cleanup; HUMAnN 3.9 coverage limitation documented.'
sbatch --job-name=bb_analysis --account="$SLURM_ACCOUNT" --partition="$SLURM_PARTITION" \
    --qos="$SLURM_LONG_QOS" --cpus-per-task="$CONTROLLER_CPUS" --mem="$CONTROLLER_MEM" --time="$CONTROLLER_TIME" \
    --output="$run/controller-%j.out" --error="$run/controller-%j.err" \
    "$here/bin/controller.sh" "$here" "$run"
