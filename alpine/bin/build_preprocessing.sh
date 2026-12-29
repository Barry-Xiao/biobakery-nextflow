#!/bin/bash
# Submit as a separate Alpine build job. Never overwrite an existing SIF.
set -euo pipefail
umask 077
fail() { echo "ERROR: $*" >&2; exit 2; }
[[ $# == 2 || $# == 3 ]] || fail 'Usage: build_preprocessing.sh /absolute/new.sif /absolute/new-build-directory [/absolute/previous.sif]'
image=$1; work=$2; previous=${3:-}
here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -L)
for p in "$here" "$image" "$work"; do [[ $p =~ ^/[A-Za-z0-9_./-]+$ && $p != / && $p != */../* && $p != */./* ]] || fail 'Use normalized absolute @-free paths'; done
[[ $image == *.sif && ! -e $image && ! -L $image && ! -e $work && ! -L $work ]] || fail 'Image/sidecar or build directory already exists'
for suffix in sha256 conda-explicit.txt versions.txt tools.sha256 def; do
    [[ ! -e $image.$suffix && ! -L $image.$suffix ]] || fail "Existing image sidecar: $image.$suffix"
done
[[ -d $(dirname "$image") && -d $(dirname "$work") ]] || fail 'Create and verify parent directories outside raw/reference trees first'
[[ $image != "$work/"* ]] || fail 'Image must be outside the build directory'
# Optional archived environment for a targeted runtime-only rebuild.
if [[ -n $previous ]]; then
    [[ $previous =~ ^/[A-Za-z0-9_./-]+$ && $previous == *.sif && $previous != */../* && $previous != */./* && $previous != "$image" ]] || fail 'Unsafe previous image path'
    [[ -f $previous && -s $previous.sha256 && -s $previous.conda-explicit.txt && -s $previous.tools.sha256 ]] || fail 'Previous image or provenance missing'
    [[ $(sha256sum "$previous" | cut -d ' ' -f 1) == $(cut -d ' ' -f 1 "$previous.sha256") ]] || fail 'Previous image SHA256 mismatch'
    grep -qx '@EXPLICIT' "$previous.conda-explicit.txt" || fail 'Previous package manifest is not explicit'
fi
if ! type module >/dev/null 2>&1; then
    for init in /etc/profile.d/modules.sh /etc/profile.d/lmod.sh; do [[ ! -r $init ]] || { source "$init"; break; }; done
fi
type module >/dev/null 2>&1 || fail 'Module initialization unavailable'
module purge
module load slurm/alpine
module list
mkdir "$work"
source "$here/bin/runtime_env.sh"
bb_runtime_env "$work/runtime" || fail 'Private runtime setup failed'
command -v apptainer
apptainer --version
df -h "$work" "$(dirname "$image")"
cp "$here/containers/preprocessing.def" "$work/"
cp "$here/bin/"{preprocess_reads,preprocessing_report,preprocessing_selftest}.py "$work/"
cd "$work"
if [[ -n $previous ]]; then
    cp "$previous.conda-explicit.txt" previous-conda-explicit.txt
    cp "$previous.tools.sha256" previous-tools.sha256
    cp "$previous.sha256" previous-image.sha256
else
    : > previous-conda-explicit.txt
    : > previous-tools.sha256
fi
apptainer build --fakeroot candidate.sif preprocessing.def 2>&1 | tee build.log
opts=(--cleanenv --pwd /tmp --no-mount home,cwd,hostfs,bind-paths,tmp --bind "$work/runtime/tmp:/tmp:rw,$work/runtime/var-tmp:/var/tmp:rw" --env TMPDIR=/tmp,PYTHONNOUSERSITE=1)
apptainer test "${opts[@]}" candidate.sif 2>&1 | tee selftest.log
grep -Fq PREPROCESSING_IMAGE_SELFTEST_PASSED selftest.log
grep -Fq PREPROCESSING_NEXTFLOW_RUNTIME_PASSED selftest.log
apptainer exec "${opts[@]}" candidate.sif /opt/qc/bin/verify-qc > versions.txt
apptainer exec "${opts[@]}" candidate.sif cat /opt/qc-conda-explicit.txt > conda-explicit.txt
grep -qx '@EXPLICIT' conda-explicit.txt
# Repeat the package check on the assembled image before publication.
if [[ -n $previous ]]; then
    LC_ALL=C grep '^https\?://' previous-conda-explicit.txt | LC_ALL=C sort -u > previous-packages.txt
    LC_ALL=C grep '^https\?://' conda-explicit.txt | LC_ALL=C sort -u > current-packages.txt
    LC_ALL=C comm -23 previous-packages.txt current-packages.txt > changed-packages.txt
    [[ -s previous-packages.txt && ! -s changed-packages.txt ]] || fail 'Previous package set not preserved; see changed-packages.txt'
    printf 'PREPROCESSING_PREVIOUS_PACKAGES_PRESERVED\n'
fi
apptainer exec "${opts[@]}" candidate.sif cat /opt/qc-tools.sha256 > tools.sha256
# Stage on destination filesystem; avoid overwriting a concurrent build.
stage=$(mktemp -d "$(dirname "$image")/.qc-stage.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
cp candidate.sif "$stage/image.sif"
ln "$stage/image.sif" "$image"
sha256sum "$image" > "$image.sha256"
cp conda-explicit.txt "$image.conda-explicit.txt"
cp versions.txt "$image.versions.txt"
cp tools.sha256 "$image.tools.sha256"
cp preprocessing.def "$image.def"
printf 'PREPROCESSING_IMAGE_READY %s\n' "$image"
