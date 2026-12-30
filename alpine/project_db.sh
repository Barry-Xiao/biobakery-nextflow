#!/bin/bash
# Internal submission adapter for the public db prepare command.
set -euo pipefail
umask 077
fail() { echo "ERROR: $*" >&2; exit 2; }
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -L)
[[ $here =~ ^/[A-Za-z0-9_./-]+$ && $# == 1 ]] || fail 'Expected verified repository and project paths'
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
run=$(python3 -s "$here/bin/project_db.py" create "$1")
if [[ $run == READY ]]; then
    echo 'REFERENCE_REUSE (already ready; no jobs submitted)'
    exit 0
fi
printf 'Reference preparation run directory: %s\n' "$run"
python3 -s "$here/bin/project_db.py" verify "$run" >/dev/null
source "$run/settings.env"
if ! type module >/dev/null 2>&1; then
    for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh; do
        if [[ -r $init ]]; then source "$init"; break; fi
    done
fi
type module >/dev/null 2>&1 || fail 'Environment modules unavailable'
module purge >&2
module load slurm/alpine >&2
source "$run/settings.env"
command -v sbatch >/dev/null || fail 'Slurm sbatch unavailable'
sbatch --job-name=bb_reference --account="$SLURM_ACCOUNT" --partition="$SLURM_PARTITION" \
    --qos="$SLURM_LONG_QOS" --cpus-per-task="$CONTROLLER_CPUS" --mem="$CONTROLLER_MEM" --time="$CONTROLLER_TIME" \
    --output="$run/controller-%j.out" --error="$run/controller-%j.err" \
    "$here/bin/reference_controller.sh" "$here" "$run"
