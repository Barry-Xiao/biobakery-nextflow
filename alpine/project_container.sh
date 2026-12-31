#!/bin/bash
# Internal submission adapter: independent Slurm job per missing selected image.
set -euo pipefail
umask 077
fail() { echo "ERROR: $*" >&2; exit 2; }
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -L)
[[ $here =~ ^/[A-Za-z0-9_./-]+$ && $# -ge 2 ]] || fail 'Expected verified repository and project paths'
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
runs=$(python3 -s "$here/bin/container_build.py" create "$@")
if [[ -z $runs ]]; then
    echo 'CONTAINER_REUSE (selected images already approved; no jobs submitted)'
    exit 0
fi
if ! type module >/dev/null 2>&1; then
    for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh; do
        if [[ -r $init ]]; then source "$init"; break; fi
    done
fi
type module >/dev/null 2>&1 || fail 'Environment modules unavailable'
module purge >&2
module load slurm/alpine >&2
command -v sbatch >/dev/null || fail 'Slurm sbatch unavailable'
while IFS= read -r run; do
    python3 -s "$here/bin/container_build.py" verify "$run"
    source "$run/settings.env"
    printf 'Container preparation run directory: %s\n' "$run"
    sbatch --job-name=bb_container --account="$SLURM_ACCOUNT" --partition="$SLURM_PARTITION" \
        --qos="$SLURM_QOS" --cpus-per-task="$BUILD_CPUS" --mem="$BUILD_MEM" --time="$BUILD_TIME" \
        --output="$run/controller-%j.out" --error="$run/controller-%j.err" \
        "$here/bin/container_controller.sh" "$here" "$run"
done <<< "$runs"
