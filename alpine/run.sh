#!/usr/bin/env bash
# Explicit development pilots, full-depth planning and analysis.
set -euo pipefail
umask 077
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 2; }
usage() {
    echo 'Usage: bash /absolute/@-free-alias/repo/alpine/run.sh --input SAMPLE.csv --preflight-only'
    echo 'Or: --input SAMPLE.csv --profiling-only [--integration-only | --functional-pilot] [--outdir DIR] [--run-name NAME] [--reads-root DIR]'
    echo 'Or: --input SAMPLE.csv (--preprocessing-pilot | --integrated-pilot) [--outdir DIR] [--run-name NAME] [--reads-root DIR]'
    echo 'Or: --input SAMPLE.csv --analysis --plan-only --resources FILE.json --reads-root DIR [--outdir DIR] [--run-name NAME]'
    echo 'Or: --input SAMPLE.csv --analysis --execution-test --resources FILE.json --reads-root DIR [--reuse-from DIR ... | --no-reuse]'
    echo 'Or: --input SAMPLE.csv --analysis --resources FILE.json --reads-root DIR [--reuse-from DIR ... | --no-reuse]'
    echo 'Use public/synthetic non-sensitive reads for development pilots and execution-test. Full-depth analysis results remain preliminary; in-place resume is not supported.'
}
if [[ $# == 1 && ( $1 == --help || $1 == -h ) ]]; then usage; exit 0; fi
sheet=; preflight=0; profiling=0; integration=0; functional=0; preprocessing=0; integrated=0; analysis=0; plan_only=0; execution_test=0; no_reuse=0; reuse_args=(); resources=; run_args=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --input) [[ $# -ge 2 && -z $sheet && $2 != --* ]] || fail 'Supply one --input SAMPLE.csv'; sheet=$2; shift 2;;
        --preflight-only) [[ $preflight == 0 ]] || fail 'Duplicate --preflight-only'; preflight=1; shift;;
        --analysis) [[ $analysis == 0 ]] || fail 'Duplicate --analysis'; analysis=1; shift;;
        --plan-only) [[ $plan_only == 0 ]] || fail 'Duplicate --plan-only'; plan_only=1; shift;;
        --execution-test) [[ $execution_test == 0 ]] || fail 'Duplicate --execution-test'; execution_test=1; shift;;
        --reuse-from) [[ $# -ge 2 && $2 != --* ]] || fail 'Missing --reuse-from DIR'; src=$2; [[ $src = /* ]] || src="$(pwd -L)/$src"; reuse_args+=(--reuse-from "$src"); shift 2;;
        --no-reuse) [[ $no_reuse == 0 ]] || fail 'Duplicate --no-reuse'; no_reuse=1; shift;;
        --resources) [[ $# -ge 2 && -z $resources && $2 != --* ]] || fail 'Supply one --resources FILE.json'; resources=$2; shift 2;;
        --integrated-pilot) [[ $integrated == 0 ]] || fail 'Duplicate --integrated-pilot'; integrated=1; shift;;
        --preprocessing-pilot) [[ $preprocessing == 0 ]] || fail 'Duplicate --preprocessing-pilot'; preprocessing=1; shift;;
        --profiling-only) [[ $profiling == 0 ]] || fail 'Duplicate --profiling-only'; profiling=1; shift;;
        --functional-pilot) [[ $functional == 0 ]] || fail 'Duplicate --functional-pilot'; functional=1; shift;;
        --integration-only) [[ $integration == 0 ]] || fail 'Duplicate --integration-only'; integration=1; shift;;
        --outdir|--run-name|--reads-root) [[ $# -ge 2 && $2 != --* ]] || fail "Missing value for $1"; run_args+=("$1" "$2"); shift 2;;
        *) usage >&2; fail "Unsupported argument: $1";;
    esac
done
[[ -n $sheet && $((preflight+profiling+preprocessing+integrated+analysis)) == 1 ]] || { usage >&2; fail 'Select exactly one run mode'; }
if [[ $analysis == 1 ]]; then
    [[ $((plan_only+execution_test)) -le 1 && -n $resources ]] || fail 'Choose at most one of --plan-only and --execution-test; --resources FILE.json required'
    [[ $no_reuse == 0 || ${#reuse_args[@]} == 0 ]] || fail 'Choose --reuse-from or --no-reuse'
    [[ $plan_only == 0 || ( $no_reuse == 0 && ${#reuse_args[@]} == 0 ) ]] || fail 'Reuse options require executable --analysis'
    [[ $resources = /* ]] || resources="$(pwd -L)/$resources"
    if [[ $plan_only == 1 ]]; then
        run_args+=(--analysis-plan)
    else
        if [[ $execution_test == 1 ]]; then run_args+=(--analysis-test); else run_args+=(--analysis); fi
        run_args+=("${reuse_args[@]}")
        if [[ $no_reuse == 1 ]]; then run_args+=(--no-reuse); fi
    fi
    run_args+=(--resources "$resources")
else
    [[ $plan_only == 0 && $execution_test == 0 && $no_reuse == 0 && ${#reuse_args[@]} == 0 && -z $resources ]] || fail '--plan-only and --resources require --analysis'
fi
if [[ $preflight == 1 && ( $integration == 1 || $functional == 1 || ${#run_args[@]} != 0 ) ]]; then fail 'Run options require an explicit pilot mode'; fi
[[ $profiling == 1 || $((functional+integration)) == 0 ]] || fail 'Functional/integration flags require profiling-only'
[[ $((functional+integration)) -le 1 ]] || fail 'Choose integration-only or functional-pilot, not both'
# Preserve the logical @-free Alpine alias. Never use realpath on tool paths.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -L)
[[ $here =~ ^/[A-Za-z0-9_./-]+$ ]] || fail 'Invoke the launcher through a verified absolute @-free Alpine alias'
[[ $sheet = /* ]] || sheet="$(pwd -L)/$sheet"
[[ -f $here/site.env ]] || fail "Copy $here/conf/legacy-site.env.example to $here/site.env and configure it; automatic setup is not implemented"
# site.env is trusted local shell configuration, not arbitrary user input.
set -a; source "$here/site.env" >&2; set +a
export DB_VERSION=${DB_VERSION:-v1}
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
command -v python3 >/dev/null || fail 'Host Python >=3.9 required'
# No DB writes, even when absent; retain manager error and exit status.
plan=$(python3 -s "$here/bin/launcher_preflight.py" --alpine-dir "$here" --input "$sheet")
if [[ $preprocessing == 1 ]]; then run_args+=(--preprocessing-pilot); fi
if [[ $integrated == 1 ]]; then run_args+=(--integrated-pilot); fi
if [[ $profiling == 1 || $preprocessing == 1 || $integrated == 1 || $analysis == 1 ]]; then
    python3 -s "$here/bin/analysis_run.py" validate --alpine-dir "$here" --input "$sheet" "${run_args[@]}"
fi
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
# Keep 006C-1 preflight fixture compatibility; production uses common runtime setup.
export NXF_VER=25.10.2 NXF_HOME="$scratch/nxf-home" NXF_TEMP="$scratch/nxf-temp" NXF_WORK="$scratch/work"
export APPTAINER_CACHEDIR="$scratch/apptainer-cache" APPTAINER_TMPDIR="$scratch/apptainer-tmp"
export TMPDIR="$scratch/tmp" TEMP="$scratch/tmp" TMP="$scratch/tmp"
mkdir -p "$NXF_HOME" "$NXF_TEMP" "$NXF_WORK" "$APPTAINER_CACHEDIR" "$APPTAINER_TMPDIR" "$TMPDIR"
(cd "$scratch" && "$NEXTFLOW_BIN" -version) > "$scratch/nextflow.version.txt" 2>&1 || { cat "$scratch/nextflow.version.txt" >&2; fail 'Nextflow version check failed'; }
grep -Eq 'version 25\.10\.2([[:space:]]|$)' "$scratch/nextflow.version.txt" || { cat "$scratch/nextflow.version.txt" >&2; fail 'Unexpected Nextflow version'; }
cat "$scratch/nextflow.version.txt" >&2
apptainer --version >&2
printf '%s\n' "$plan"
if [[ $preflight == 1 ]]; then
    echo 'LAUNCHER_PREFLIGHT_PASSED (no job submitted; no references changed)'
    exit 0
fi
if [[ $integration == 1 ]]; then run_args+=(--integration-only); fi
if [[ $functional == 1 ]]; then run_args+=(--functional-pilot); fi
run=$(printf '%s\n' "$plan" | python3 -s "$here/bin/analysis_run.py" create --alpine-dir "$here" --input "$sheet" "${run_args[@]}")
printf 'Analysis run directory: %s\n' "$run"
if [[ $plan_only == 1 ]]; then
    # This plan-only run cannot execute or prepare references. Resolve actual
    # configs only if the sealed release is already ready; no Slurm submission.
    action=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["action"])' "$run/initial-status.json")
    if [[ $action == reuse ]]; then
        python3 -s "$here/bin/analysis_run.py" ready --alpine-dir "$here" --run "$run" > "$run/ready-status.json"
        python3 -s "$here/bin/analysis_run.py" qc-image-check --alpine-dir "$here" --run "$run"
        source "$run/binds.env"
        (cd "$scratch"; "$NEXTFLOW_BIN" -C "$run/resources-analysis.config" config -profile alpine_analysis -flat "${here%/alpine}") > "$run/provenance/nextflow-config.txt"
        (cd "$scratch"; "$NEXTFLOW_BIN" -C "$run/resources-preprocessing.config" config -flat "${here%/alpine}") > "$run/provenance/preprocessing-config.txt"
        (cd "$scratch"; "$NEXTFLOW_BIN" -C "$run/resources-functional_tables.config" config -flat "${here%/alpine}") > "$run/provenance/functional-tables-config.txt"
        for check in config-check qc-config-check functional-config-check; do
            python3 -s "$here/bin/analysis_run.py" "$check" --alpine-dir "$here" --run "$run"
        done
        echo 'ANALYSIS_PLAN_CONFIGS_PASSED (configuration parsing and runtime identity checks; no tasks executed)'
    else
        echo 'ANALYSIS_PLAN_CONFIGS_DEFERRED (reference not ready; no preparation requested)'
    fi
    echo 'ANALYSIS_PLAN_ONLY_COMPLETED (no jobs submitted)'
    exit 0
fi
# Do not export temporary preflight directories to the controller; it initializes
# all runtime paths after loading modules, using the saved nonsecret settings.
unset TMPDIR TEMP TMP NXF_HOME NXF_TEMP NXF_WORK APPTAINER_CACHEDIR APPTAINER_TMPDIR
job_name=bb_pilot
if [[ $execution_test == 1 ]]; then
    job_name=bb_execution_test
    echo 'EXECUTION TEST ONLY: use public/synthetic non-sensitive reads; preliminary cohort only; automatic verified cleanup.'
elif [[ $analysis == 1 ]]; then
    job_name=bb_analysis
    echo 'FULL-DEPTH ANALYSIS: preliminary results; automatic verified cleanup; HUMAnN 3.9 coverage limitation documented.'
fi
sbatch --job-name="$job_name" --account="$SLURM_ACCOUNT" --partition="$SLURM_PARTITION" \
    --qos="$SLURM_LONG_QOS" --cpus-per-task="$CONTROLLER_CPUS" --mem="$CONTROLLER_MEM" --time="$CONTROLLER_TIME" \
    --output="$run/controller-%j.out" --error="$run/controller-%j.err" \
    "$here/bin/controller.sh" "$here" "$run"
