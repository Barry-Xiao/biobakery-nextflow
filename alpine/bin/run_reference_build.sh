#!/bin/bash
# 006B-2 development launcher. Routine analysis integration follows in 006C.
set -euo pipefail
umask 077
fail() { echo "ERROR: $*" >&2; exit 1; }
safe_path() { [[ $1 =~ ^/[A-Za-z0-9_./-]+$ && $1 != / ]] || fail "Unsafe path: $1; use verified @-free Alpine alias"; }
if [[ ${1:-} == --controller ]]; then
    [[ $# == 3 ]] || fail 'Internal controller requires alpine directory and run directory'
    here=$2; run=$3; controller=1
else
    [[ $# == 0 ]] || fail 'Usage: bash alpine/bin/run_reference_build.sh'
    here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -L)
    controller=0
fi
safe_path "$here"
[[ -f $here/site.env ]] || fail "Configure $here/site.env first"
set -a; source "$here/site.env"; set +a
: "${DB_ROOT:?}" "${RUN_ROOT:?}" "${PROFILE_SIF:?}" "${SLURM_ACCOUNT:?}" "${SLURM_PARTITION:?}"
DB_VERSION=${DB_VERSION:-v1}
[[ $DB_VERSION == v1 ]] || fail 'Only reference v1 is supported'
[[ ${NXF_VER:-25.10.2} == 25.10.2 && ${NEXTFLOW_MODULE:-nextflow/25.10.2} == nextflow/25.10.2 ]] || fail 'Use tested Nextflow module and NXF_VER=25.10.2'
for p in "$DB_ROOT" "$RUN_ROOT" "$PROFILE_SIF"; do safe_path "$p"; done
[[ -r $PROFILE_SIF && -r $PROFILE_SIF.sha256 ]] || fail 'Missing profiling SIF or SHA256 sidecar'
# Long QoS is reserved for the controller and host index (>24 h).
export REFERENCE_QOS=${SLURM_LONG_QOS:-cpu-long}
export REFERENCE_NORMAL_QOS=${SLURM_QOS:-cpu-normal}
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
if [[ $controller == 0 ]]; then
    command -v sbatch >/dev/null || fail 'Load slurm/alpine first'
    python3 "$here/bin/database_manager.py" --db-root "$DB_ROOT" --db-version "$DB_VERSION" status
    mkdir -p "$RUN_ROOT/reference-build"
    run=$(mktemp -d "$RUN_ROOT/reference-build/build.XXXXXX")
    safe_path "$run"
    printf 'Reference build run directory: %s\n' "$run"
    sbatch --job-name=bb_ref_build --account="$SLURM_ACCOUNT" --partition="$SLURM_PARTITION" \
        --qos="$REFERENCE_QOS" --cpus-per-task=2 --mem=8G --time=7-00:00:00 \
        --output="$run/controller-%j.out" --error="$run/controller-%j.err" \
        "$here/bin/run_reference_build.sh" --controller "$here" "$run"
    exit
fi
safe_path "$run"
if ! type module >/dev/null 2>&1; then
    for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh; do
        if [[ -r $init ]]; then source "$init"; break; fi
    done
fi
type module >/dev/null 2>&1 || fail 'Environment modules unavailable in controller'
module purge
module load slurm/alpine
module load nextflow/25.10.2
# Alpine module sets @-containing defaults; override AFTER module loading.
export NXF_VER=25.10.2 NXF_HOME="$RUN_ROOT/.nextflow-home" NXF_TEMP="$run/nxf-temp" NXF_WORK="$run/work"
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
mkdir -p "$NXF_HOME" "$NXF_TEMP" "$NXF_WORK" "$run/reports"
cd "$run"
NXF=${NEXTFLOW_BIN:-nextflow}
"$NXF" -version > nextflow.version.txt 2>&1
grep -Fq 'version 25.10.2 ' nextflow.version.txt || fail 'Unexpected Nextflow version'
sha256sum "$here/conf/references/v1.yaml" "$here/bin/database_manager.py" "$here/bin/reference_component_builder.py" "$here/bin/reference_source_audit.py" "$here/workflows/prepare_reference_databases.nf" "$here/conf/reference-build.config" > code.sha256
printf 'DB_ROOT=%s\nDB_VERSION=%s\nPROFILE_SIF=%s\nNXF_HOME=%s\nNXF_TEMP=%s\nNXF_WORK=%s\n' "$DB_ROOT" "$DB_VERSION" "$PROFILE_SIF" "$NXF_HOME" "$NXF_TEMP" "$NXF_WORK" > build.settings.txt
"$NXF" -log "$run/nextflow.log" -C "$here/conf/reference-build.config" run "$here/workflows/prepare_reference_databases.nf" \
    -work-dir "$NXF_WORK" --db_root "$DB_ROOT" --db_version "$DB_VERSION" \
    --manager "$here/bin/database_manager.py" --builder "$here/bin/reference_component_builder.py" \
    --profile_sif "$PROFILE_SIF" --report_dir "$run/reports"
# Final independent lightweight check, not a cached NF task.
python3 "$here/bin/database_manager.py" --db-root "$DB_ROOT" --db-version "$DB_VERSION" status > "$run/summary.json"
python3 - "$run/summary.json" "$run/reports/release.json" <<'PY'
import json,sys
with open(sys.argv[1]) as f: a=json.load(f)
with open(sys.argv[2]) as f: b=json.load(f)
if a['state']!='ready' or a!=b: raise SystemExit('Final reference status does not match sealed release report')
print('REFERENCE_DATABASE_BUILD_PASSED (v1 sealed; biological profiling pending)')
print(json.dumps(a,indent=2,sort_keys=True))
PY
