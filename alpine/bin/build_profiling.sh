#!/bin/bash -l
# Submit from repository root; pass absolute recipe and target paths.
set -euo pipefail
umask 077
[[ $# == 2 && "$1" = /* && "$2" = /* ]] || { echo 'Usage: build_profiling.sh /abs/recipe.def /abs/profiling.sif' >&2; exit 2; }
recipe=$1
image=$2
[[ -r "$recipe" && "$image" == *.sif && ! -e "$image" ]] || { echo 'Missing recipe or target already exists; never overwrite a validated image' >&2; exit 2; }
mkdir -p "$(dirname "$image")"
# Build locally on compute-node temporary storage; keep final image on shared storage.
base=${SLURM_TMPDIR:-${TMPDIR:-/tmp}}
[[ -d "$base" && -w "$base" ]] || base=/tmp
buildtmp=$(mktemp -d "$base/bb-build.XXXXXXXX")
stage=$(mktemp -d "$(dirname "$image")/.bb-stage.XXXXXXXX")
trap 'rm -rf -- "$buildtmp" "$stage"' EXIT
export APPTAINER_TMPDIR="$buildtmp/tmp"
export APPTAINER_CACHEDIR="$buildtmp/cache"
mkdir -p "$APPTAINER_TMPDIR" "$APPTAINER_CACHEDIR"
command -v apptainer
apptainer --version
hostname
printf 'Build temp: %s\n' "$buildtmp"
df -h "$buildtmp" "$(dirname "$image")"
apptainer build --fakeroot "$stage/profiling.sif" "$recipe"
# A clean environment ensures no Alpine modules accidentally provide the tools.
apptainer exec --cleanenv "$stage/profiling.sif" /opt/bb-aligner-bin/verify-aligners
apptainer exec --cleanenv "$stage/profiling.sif" metaphlan --help > "$stage/metaphlan.help.txt" 2>&1
apptainer exec --cleanenv "$stage/profiling.sif" humann --help > "$stage/humann.help.txt" 2>&1
for flag in --bowtie2_exe --bowtie2_build; do
    grep -Fq -- "$flag" "$stage/metaphlan.help.txt"
done
for flag in --bowtie2 --diamond; do
    grep -Eq -- "(^|[[:space:]])${flag}([[:space:]=]|$)" "$stage/humann.help.txt"
done
apptainer exec --cleanenv "$stage/profiling.sif" cat /opt/bb-aligners.sha256 > "$stage/aligners.sha256"
apptainer exec --cleanenv "$stage/profiling.sif" metaphlan --version 2>&1 | tee "$stage/metaphlan.txt"
apptainer exec --cleanenv "$stage/profiling.sif" humann --version 2>&1 | tee "$stage/humann.txt"
grep -Eq '4\.1\.1([^0-9]|$)' "$stage/metaphlan.txt"
grep -Eq '3\.9([^0-9]|$)' "$stage/humann.txt"
apptainer exec --cleanenv "$stage/profiling.sif" bowtie2 --version | tee "$stage/bowtie2.txt"
grep -Eq 'version 2\.5\.0([^0-9]|$)' "$stage/bowtie2.txt"
apptainer exec --cleanenv "$stage/profiling.sif" diamond version | tee "$stage/diamond.txt"
apptainer exec --cleanenv "$stage/profiling.sif" cat /opt/bb-conda-explicit.txt > "$stage/conda-explicit.txt"
apptainer exec --cleanenv "$stage/profiling.sif" cat /opt/bb-aligners-conda-explicit.txt > "$stage/aligners-conda-explicit.txt"
grep -qx '@EXPLICIT' "$stage/conda-explicit.txt"
grep -qx '@EXPLICIT' "$stage/aligners-conda-explicit.txt"
# Do not overwrite a concurrent build. Hard link on same filesystem is atomic.
ln "$stage/profiling.sif" "$image"
sha256sum "$image" > "$image.sha256"
cp "$recipe" "$image.def"
cp "$stage/conda-explicit.txt" "$image.conda-explicit.txt"
cp "$stage/aligners-conda-explicit.txt" "$image.aligners-conda-explicit.txt"
cp "$stage/aligners.sha256" "$image.aligners.sha256"
cat "$stage/"{metaphlan,humann,bowtie2,diamond}.txt > "$image.versions.txt"
printf 'Container built and version checks passed: %s\n' "$image"
