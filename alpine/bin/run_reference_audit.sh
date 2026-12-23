#!/bin/bash
# 006B-1 development launcher. The ordinary analysis launcher is unchanged.
# Run from an @-free alias of the repository; reads the existing alpine/site.env.
set -euo pipefail
umask 077
fail() { echo "ERROR: $*" >&2; exit 1; }
safe_path() { [[ $1 =~ ^/[A-Za-z0-9_./-]+$ && $1 != / ]] || fail "Unsafe path: $1; use verified @-free Alpine alias"; }
if [[ ${1:-} == --controller ]]; then
    [[ $# == 4 ]] || fail 'Internal controller requires alpine directory, mode, run directory'
    here=$2; mode=$3; run=$4; controller=1
else
    [[ $# == 1 ]] || fail 'Usage: bash alpine/bin/run_reference_audit.sh probe|audit'
    here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -L)
    mode=$1; controller=0
fi
case "$mode" in probe|audit) ;; *) fail "Unknown mode: $mode";; esac
safe_path "$here"
[[ -f $here/site.env ]] || fail "Configure $here/site.env first"
set -a; source "$here/site.env"; set +a
: "${DB_ROOT:?Set DB_ROOT in alpine/site.env}" "${RUN_ROOT:?Set RUN_ROOT in alpine/site.env}"
DB_VERSION=${DB_VERSION:-v1}
[[ $DB_VERSION == v1 ]] || fail 'Only reference v1 is supported in 006B-1'
safe_path "$DB_ROOT"; safe_path "$RUN_ROOT"
# Do not read host Conda or Perl installation configuration.
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
export REFERENCE_QOS=${SLURM_LONG_QOS:-cpu-long}
: "${SLURM_ACCOUNT:?}" "${SLURM_PARTITION:?}"
if [[ $mode == probe ]]; then export REFERENCE_QOS=${SLURM_QOS:-cpu-normal}; fi
if [[ $controller == 0 ]]; then
    command -v sbatch >/dev/null || fail 'Load slurm/alpine before submission'
    # Validate the lock and path without making a release or doing a download.
    python3 "$here/bin/database_manager.py" --db-root "$DB_ROOT" --db-version "$DB_VERSION" status
    mkdir -p "$RUN_ROOT/reference-audit"
    run=$(mktemp -d "$RUN_ROOT/reference-audit/$mode.XXXXXX")
    safe_path "$run"
    printf 'Reference %s run directory: %s\n' "$mode" "$run"
    # Audit is a distinct development job, not normal analysis initialization.
    time=01:00:00; [[ $mode != audit ]] || time=7-00:00:00
    sbatch --job-name="bb_ref_$mode" --account="$SLURM_ACCOUNT" --partition="$SLURM_PARTITION" \
        --qos="$REFERENCE_QOS" --cpus-per-task=2 --mem=8G --time="$time" \
        --output="$run/controller-%j.out" --error="$run/controller-%j.err" \
        "$here/bin/run_reference_audit.sh" --controller "$here" "$mode" "$run"
    exit
fi
safe_path "$run"
# Slurm non-login shells may not expose the module function. Fail explicitly.
if ! type module >/dev/null 2>&1; then
    for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh; do
        if [[ -r $init ]]; then source "$init"; break; fi
    done
fi
type module >/dev/null 2>&1 || fail 'Environment modules unavailable in controller'
module purge
module load slurm/alpine
module load "${NEXTFLOW_MODULE:-nextflow/25.10.2}"
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
cd "$run"
mkdir -p reports
NXF=${NEXTFLOW_BIN:-nextflow}
"$NXF" -version > nextflow.version.txt 2>&1
grep -Fq "version ${NXF_VER:-25.10.2} " nextflow.version.txt || fail 'Unexpected Nextflow version'
sha256sum "$here/conf/references/v1.yaml" "$here/bin/reference_source_audit.py" "$here/workflows/audit_reference_sources.nf" "$here/conf/reference-audit.config" > code.sha256
printf 'DB_ROOT=%s\nDB_VERSION=%s\nMODE=%s\n' "$DB_ROOT" "$DB_VERSION" "$mode" > audit.settings.txt
"$NXF" -log "$run/nextflow.log" -C "$here/conf/reference-audit.config" run "$here/workflows/audit_reference_sources.nf" \
    -work-dir "$run/work" --db_root "$DB_ROOT" --db_version "$DB_VERSION" --audit_mode "$mode" \
    --audit_script "$here/bin/reference_source_audit.py" --report_dir "$run/reports"
# Aggregate only on successful completion; the report paths are small JSON.
python3 - "$run" "$here/conf/references/v1.yaml" "$mode" <<'PY'
import hashlib, json, pathlib, sys
run, lock = map(pathlib.Path, sys.argv[1:3]); mode=sys.argv[3]
raw=lock.read_bytes(); spec=json.loads(raw); sha=hashlib.sha256(raw).hexdigest()
reports=[]
for name in spec['components']:
    data=json.loads((run/'reports'/f'{name}.json').read_text())
    if data['component'] != name or data['mode'] != mode or data['lock_sha256'] != sha:
        raise SystemExit(f'Inconsistent audit report: {name}')
    reports.append(data)
summary={'mode':mode, 'lock_sha256':sha, 'candidate_only':True, 'components':reports}
with (run/'summary.json').open('x') as f:
    json.dump(summary,f,indent=2,sort_keys=True); f.write('\n')
print('REFERENCE_SOURCE_'+mode.upper()+'_PASSED (candidate only; no v1 published)')
print(run/'summary.json')
PY
