#!/bin/bash
# 006C-2: one Slurm controller; never launch production preprocessing yet.
set -euo pipefail
umask 077
fail() { echo "ERROR: $*" >&2; exit 2; }
[[ $# == 2 ]] || fail 'Use alpine/run.sh to submit a new pilot controller'
here=$1; run=$2
for p in "$here" "$run"; do [[ $p =~ ^/[A-Za-z0-9_./-]+$ && $p != / ]] || fail 'Unsafe controller path'; done
repo=${here%/alpine}
cd "$run"
exec 9>controller.lock
flock -n 9 || fail 'Another controller is active'
[[ ! -e controller.started ]] || fail 'Controller already started; resume not enabled yet'
: > controller.started
trap 'rc=$?; printf "%s\n" "$rc" > "$run/controller.exit"; exit "$rc"' EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
trap 'exit 129' HUP
if ! type module >/dev/null 2>&1; then
    for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh; do
        if [[ -r $init ]]; then source "$init"; break; fi
    done
fi
type module >/dev/null 2>&1 || fail 'Environment modules unavailable'
# Verify the immutable run inputs BEFORE sourcing the saved settings.
python3 -s "$here/bin/analysis_run.py" verify --alpine-dir "$here" --run "$run"
source "$run/settings.env"
module purge
module load slurm/alpine
module load "$NEXTFLOW_MODULE"
module list > "$run/provenance/modules.txt" 2>&1
source "$here/bin/runtime_env.sh"
bb_runtime_env "$run/runtime" || fail 'Unable to establish safe writable runtime directories'
command -v "$NEXTFLOW_BIN" >/dev/null
command -v apptainer >/dev/null
command -v sbatch >/dev/null
mkdir -p "$run/provenance" "$run/reports"
"$NEXTFLOW_BIN" -version > "$run/provenance/nextflow.version.txt" 2>&1
grep -Eq 'version 25\.10\.2([[:space:]]|$)' "$run/provenance/nextflow.version.txt" || fail 'Unexpected Nextflow version'
apptainer --version > "$run/provenance/apptainer.version.txt"
env | grep -E '^(TMPDIR|TEMP|TMP|NXF_(VER|HOME|TEMP|WORK|APPTAINER_HOME_MOUNT)|APPTAINER_(CACHEDIR|TMPDIR))=' | sort > "$run/provenance/runtime-env.txt"
export REFERENCE_NORMAL_QOS="$SLURM_QOS" REFERENCE_QOS="$SLURM_LONG_QOS"
# Recheck actual site and image after queue waiting, not only on submission.
python3 -s "$here/bin/launcher_preflight.py" --alpine-dir "$here" --input "$run/samplesheet.csv" > "$run/controller-preflight.json"
action=$(python3 - "$run/initial-status.json" "$run/controller-preflight.json" <<'PY'
import json,sys
with open(sys.argv[1]) as f: a=json.load(f)
with open(sys.argv[2]) as f: b=json.load(f)
if a['profile_sif_sha256']!=b['profile_sif_sha256'] or a['reference']['lock_sha256']!=b['reference']['lock_sha256']:
    raise SystemExit('SIF or reference lock changed while queued')
if a['reference']['state']=='ready' and (b['reference']['state']!='ready' or a['reference']['manifest_sha256']!=b['reference']['manifest_sha256']):
    raise SystemExit('Previously ready reference changed; stop without recovery')
print(b['action'])
PY
)
manager() { python3 -s "$here/bin/database_manager.py" --db-root "$DB_ROOT" --db-version "$DB_VERSION" "$@"; }
phase() {
    local name=$1; shift
    local base="$run/$name"
    mkdir -p "$base/work" "$base/reports"
    (
        cd "$base"
        export NXF_WORK="$base/work"
        printf '%q ' "$NEXTFLOW_BIN" -log "$base/nextflow.log" "$@" -work-dir "$NXF_WORK" \
            -with-trace "$base/reports/trace.tsv" -with-report "$base/reports/report.html" \
            -with-timeline "$base/reports/timeline.html" -with-dag "$base/reports/dag.html" > "$base/command.txt"
        printf '\n' >> "$base/command.txt"
        "$NEXTFLOW_BIN" -log "$base/nextflow.log" "$@" -work-dir "$NXF_WORK" \
            -with-trace "$base/reports/trace.tsv" -with-report "$base/reports/report.html" \
            -with-timeline "$base/reports/timeline.html" -with-dag "$base/reports/dag.html"
    )
}
case "$action" in
    reuse) echo 'REFERENCE_REUSE (no acquisition or construction submitted)';;
    prepare|resume_preparation)
        manager initialize > "$run/reference-initialize.json"
        phase acquisition -C "$here/conf/reference-acquire.config" run "$here/workflows/acquire_reference_sources.nf" \
            --db_root "$DB_ROOT" --db_version "$DB_VERSION" --builder "$here/bin/reference_component_builder.py" \
            --report_dir "$run/acquisition/reports"
        phase construction -C "$here/conf/reference-build.config" run "$here/workflows/prepare_reference_databases.nf" \
            --db_root "$DB_ROOT" --db_version "$DB_VERSION" --manager "$here/bin/database_manager.py" \
            --builder "$here/bin/reference_component_builder.py" --profile_sif "$PROFILE_SIF" \
            --report_dir "$run/construction/reports" --require_acquired true;;
    *) fail 'Unrecognized reference route';;
esac
# Independently check sealed identity, snapshot manifest and generate bind plan.
python3 -s "$here/bin/analysis_run.py" ready --alpine-dir "$here" --run "$run" > "$run/ready-status.json"
source "$run/binds.env"
mode=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["mode"])' "$run/run-identity.json")
profile=alpine_pilot; params_file=smoke.yaml
if [[ $mode == functional_pilot ]]; then
    profile=alpine_functional_pilot; params_file=functional-pilot.yaml
fi
# Resolve the actual analysis configuration before any profiling is permitted.
"$NEXTFLOW_BIN" -C "$here/conf/pilot.config" config -profile "$profile" -flat "$repo" > "$run/provenance/nextflow-config.txt"
python3 -s "$here/bin/analysis_run.py" config-check --alpine-dir "$here" --run "$run"
phase mount-probe -C "$here/conf/integration-probe.config" run "$here/workflows/probe_pilot_mounts.nf" \
    --bind_plan "$run/provenance/bind-plan.json" --probe_script "$here/bin/verify_pilot_mounts.py" \
    --report_dir "$run/mount-probe/reports"
python3 - "$run/mount-probe/reports/mount-probe.json" <<'PY'
import json,sys
with open(sys.argv[1]) as f: a=json.load(f)
if a['status']!='passed' or not a['work_writable']: raise SystemExit('Mount probe did not pass')
PY
if [[ $mode == integration_only ]]; then
    echo 'LAUNCHER_INTEGRATION_PASSED (no biological profiling; ready reference; read-only mount probe passed)'
    exit 0
fi
[[ $mode == profiling_only || $mode == functional_pilot ]] || fail 'Unexpected run mode'
# Explicit clean-read pilot only, not final scientific workflow.
python3 -s "$here/bin/analysis_run.py" verify --alpine-dir "$here" --run "$run"
manager status > "$run/pre-analysis-status.json"
python3 - "$run/pre-analysis-status.json" "$run/provenance/reference-status.json" <<'PY'
import json,sys
with open(sys.argv[1]) as f: a=json.load(f)
with open(sys.argv[2]) as f: b=json.load(f)
if a!=b or a['state']!='ready': raise SystemExit('Reference changed before analysis')
PY
phase analysis -C "$here/conf/pilot.config" run "$repo/main.nf" -profile "$profile" \
    -params-file "$run/$params_file" --samplesheet "$run/samplesheet.csv" --outdir "$run/results"
if [[ $mode == functional_pilot ]]; then
    python3 -s "$here/bin/taxonomy_replay.py" merge --run "$run"
    test -s "$run/results/taxonomy_metaphlan_4.1.1/validation.json" || fail 'Taxonomic validation report missing'
    echo 'TAXONOMIC_PILOT_COMPLETED (one mapping; two native profiles)'
    phase functional-tables -C "$here/conf/functional-tables.config" run "$here/workflows/functional_tables.nf" \
        --run_dir "$run" --script "$here/bin/functional_tables.py" --utility_dir "$UTILITY_DB" \
        --outdir "$run/results"
    test -s "$run/results/functional_humann_3.9/validation.json" || fail 'Functional output validation report missing'
    echo 'FUNCTIONAL_PILOT_COMPLETED (preliminary; HUMAnN coverage limitation documented)'
else
    echo 'PILOT_PROFILING_COMPLETED (baseline only; review outputs)'
fi
