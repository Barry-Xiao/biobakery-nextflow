#!/usr/bin/env bash
set -euo pipefail
umask 077
here=${1:?absolute alpine directory required}
repo=$(cd "$here/.." && pwd)
run=${2:?}; resume=${3:-}
set -a; source "$here/site.env"; set +a
cd "$run"
# Avoid concurrent controllers sharing a Nextflow cache/workdir.
exec 9>controller.lock
flock -n 9 || { echo 'Another controller is active' >&2; exit 1; }
command -v apptainer >/dev/null
command -v sbatch >/dev/null
mkdir -p provenance
# Refuse changes to run configuration on resume; new science requires a new run root.
manifest=$(mktemp)
trap 'rm -f "$manifest"' EXIT
{
    git -C "$repo" rev-parse HEAD
    git -C "$repo" status --porcelain --untracked-files=no
    sha256sum "$here/site.env" "$here/conf/alpine.config" "$here/conf/smoke.yaml" "$run/samplesheet.csv" "$PROFILE_SIF"
    cat "$here/upstream.commit"
} > "$manifest"
if [[ -e provenance/run_identity.txt ]]; then cmp -s "$manifest" provenance/run_identity.txt || { echo 'Run identity changed; use a fresh run root' >&2; exit 1; }; else cp "$manifest" provenance/run_identity.txt; fi
apptainer exec --bind "$BIND_ROOTS" "$PROFILE_SIF" metaphlan --version 2>&1 | tee provenance/metaphlan.version.txt
apptainer exec --bind "$BIND_ROOTS" "$PROFILE_SIF" humann --version 2>&1 | tee provenance/humann.version.txt
grep -Eq '4\.1\.1([^0-9]|$)' provenance/metaphlan.version.txt
grep -Eq '3\.9([^0-9]|$)' provenance/humann.version.txt
apptainer exec --bind "$BIND_ROOTS" "$PROFILE_SIF" bowtie2 --version > provenance/bowtie2.version.txt
apptainer exec --bind "$BIND_ROOTS" "$PROFILE_SIF" diamond version > provenance/diamond.version.txt
"$NEXTFLOW_BIN" -version > provenance/nextflow.version.txt
args=(); [[ "$resume" != --resume ]] || args=(-resume)
"$NEXTFLOW_BIN" -log "$run/nextflow.log" run "$repo/main.nf" -c "$here/conf/alpine.config" -params-file "$here/conf/smoke.yaml" -work-dir "$run/work" --samplesheet "$run/samplesheet.csv" --outdir "$run/results" "${args[@]}"
