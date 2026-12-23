#!/bin/bash -l
# Submit from repository root; pass absolute recipe, target and validated diagnostic directory.
set -euo pipefail
umask 077
[[ $# == 3 && "$1" = /* && "$2" = /* && "$3" = /* ]] || { echo 'Usage: build_profiling.sh /abs/recipe.def /abs/profiling.sif /abs/validated-diagnostic-dir' >&2; exit 2; }
recipe=$1
image=$2
validated=$3
for f in conda-explicit.txt humann-3.9.tar.gz diagnostic.log pip-freeze.txt aligners-before.sha256 aligners-after.sha256; do
    [[ -s "$validated/$f" ]] || { echo "Missing diagnostic record: $validated/$f" >&2; exit 2; }
done
grep -Fq "SINGLE_ENV_DIAGNOSTIC_PASSED" "$validated/diagnostic.log"
cmp "$validated/aligners-before.sha256" "$validated/aligners-after.sha256"
grep -qx "@EXPLICIT" "$validated/conda-explicit.txt"
printf '%s  %s\n' d018ddbbe45f5e3e11080620b4ae5f1737ba213d2c8cecdc8237859f853b2287 "$validated/humann-3.9.tar.gz" | sha256sum -c -
[[ -r "$recipe" && "$image" == *.sif && ! -e "$image" ]] || { echo 'Missing recipe or target already exists; never overwrite a validated image' >&2; exit 2; }
mkdir -p "$(dirname "$image")"
# Build locally on compute-node temporary storage; keep final image on shared storage.
base=${SLURM_TMPDIR:-${TMPDIR:-/tmp}}
[[ -d "$base" && -w "$base" && "$base" != *@* ]] || base=/tmp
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
cp "$validated/conda-explicit.txt" "$validated/humann-3.9.tar.gz" "$buildtmp/"
# Relative %files inputs are staged in the build working directory.
(cd "$buildtmp"; apptainer build --fakeroot "$stage/profiling.sif" "$recipe")
# A clean environment ensures no Alpine modules accidentally provide the tools.
apptainer test --cleanenv "$stage/profiling.sif"
apptainer exec --cleanenv "$stage/profiling.sif" /opt/bb/bin/verify-aligners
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
grep -Eq 'version 2\.5\.5([^0-9]|$)' "$stage/bowtie2.txt"
apptainer exec --cleanenv "$stage/profiling.sif" diamond version | tee "$stage/diamond.txt"
apptainer exec --cleanenv "$stage/profiling.sif" cat /opt/bb-conda-explicit.txt > "$stage/conda-explicit.txt"
apptainer exec --cleanenv "$stage/profiling.sif" cat /opt/bb-pip-freeze.txt > "$stage/pip-freeze.txt"
apptainer exec --cleanenv "$stage/profiling.sif" cat /opt/bb-aligners-before.sha256 > "$stage/aligners-before.sha256"
cmp "$stage/aligners-before.sha256" "$stage/aligners.sha256"
cmp "$validated/conda-explicit.txt" "$stage/conda-explicit.txt"
grep -qx '@EXPLICIT' "$stage/conda-explicit.txt"
grep -Eq 'version 2\.2\.9([^0-9]|$)' "$stage/diamond.txt"
# Do not overwrite a concurrent build. Hard link on same filesystem is atomic.
ln "$stage/profiling.sif" "$image"
sha256sum "$image" > "$image.sha256"
cp "$recipe" "$image.def"
cp "$stage/conda-explicit.txt" "$image.conda-explicit.txt"
cp "$stage/pip-freeze.txt" "$image.pip-freeze.txt"
cp "$stage/aligners-before.sha256" "$image.aligners-before.sha256"
cp "$validated/pip-freeze.txt" "$image.diagnostic-pip-freeze.txt"
sha256sum "$validated/humann-3.9.tar.gz" > "$image.humann-source.sha256"
cp "$stage/aligners.sha256" "$image.aligners.sha256"
cat "$stage/"{metaphlan,humann,bowtie2,diamond}.txt > "$image.versions.txt"
printf 'Container built and version checks passed: %s\n' "$image"
