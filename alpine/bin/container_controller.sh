#!/bin/bash
# Build one independent container. No biological samples or reference downloads.
set -euo pipefail
umask 077
fail() { echo "ERROR: $*" >&2; exit 2; }
[[ $# == 2 ]] || fail 'Use biobakery-alpine container prepare'
here=$1; run=$2
for p in "$here" "$run"; do [[ $p =~ ^/[A-Za-z0-9_./-]+$ && $p != / ]] || fail 'Unsafe controller path'; done
export PYTHONNOUSERSITE=1
unset PYTHONPATH PYTHONHOME
python3 -s "$here/bin/container_build.py" verify "$run"
cd "$run"
(set -C; : > controller.started) || fail 'Container controller already started'
trap 'rc=$?; (set -C; printf "%s\n" "$rc" > "$run/controller.exit"); exit "$rc"' EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
trap 'exit 129' HUP
if ! type module >/dev/null 2>&1; then
    for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh; do
        if [[ -r $init ]]; then source "$init"; break; fi
    done
fi
type module >/dev/null 2>&1 || fail 'Environment modules unavailable'
module purge
module load slurm/alpine
command -v apptainer
apptainer --version
python3 -s "$here/bin/container_build.py" execute "$run"
