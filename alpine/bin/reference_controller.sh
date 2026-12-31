#!/bin/bash
# Reference-only controller. No samples, no biological processing, no cleanup.
set -euo pipefail
umask 077
fail() { echo "ERROR: $*" >&2; exit 2; }
[[ $# == 2 ]] || fail 'Use biobakery-alpine db prepare'
here=$1; run=$2
for p in "$here" "$run"; do [[ $p =~ ^/[A-Za-z0-9_./-]+$ && $p != / ]] || fail 'Unsafe controller path'; done
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
python3 -s "$here/bin/project_db.py" verify "$run" >/dev/null
cd "$run"
# Exclusively create the start marker; never re-execute a submitted snapshot.
(set -C; : > controller.started) || fail 'Reference controller already started'
trap 'rc=$?; (set -C; printf "%s\n" "$rc" > "$run/controller.exit"); exit "$rc"' EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
trap 'exit 129' HUP
source "$run/settings.env"
if ! type module >/dev/null 2>&1; then
    for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh; do
        if [[ -r $init ]]; then source "$init"; break; fi
    done
fi
type module >/dev/null 2>&1 || fail 'Environment modules unavailable'
module purge
module load slurm/alpine
module load "$NEXTFLOW_MODULE"
source "$run/settings.env"
source "$here/bin/runtime_env.sh"
bb_runtime_env "$run/runtime" || fail 'Unable to establish safe runtime directories'
command -v apptainer
command -v sbatch
"$NEXTFLOW_BIN" -version > "$run/nextflow.version.txt" 2>&1
grep -Eq 'version 25\.10\.2([[:space:]]|$)' "$run/nextflow.version.txt" || fail 'Unexpected Nextflow version'
export REFERENCE_NORMAL_QOS="$SLURM_QOS" REFERENCE_QOS="$SLURM_LONG_QOS"
python3 -s "$here/bin/project_db.py" verify "$run" > "$run/controller-preflight.json"
python3 -s "$here/bin/container_build.py" verify-use "$run" db
action=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["action"])' "$run/controller-preflight.json")
source "$here/bin/reference_phases.sh"
prepare_reference
manager verify > "$run/ready-status.json"
echo REFERENCE_PREPARATION_PASSED
