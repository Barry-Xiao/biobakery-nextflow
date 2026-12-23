# Alpine bring-up: profiling image

Baseline only; no study FASTQs or reference downloads are required yet.
The verified environment is Nextflow module `nextflow/25.10.2`, account
`amc-general`, partition `acpu`, Apptainer 1.4.5-3.el8, and fallback module
`bowtie2/2.5.0`. Nested controller submission passed using `cpu-testing`.

From repository root on Alpine (login node):

```bash
module load slurm/alpine
image_dir="/projects/$USER/biobakery_images"
mkdir -p "$image_dir"
image="$image_dir/profiling-mpa4.1.1-humann3.9-bt2.5.0.sif"
sbatch --job-name=bb_build --account=amc-general --partition=acpu \
    --qos=cpu-normal --cpus-per-task=4 --mem=16G --time=04:00:00 \
    --output="$image_dir/build-%j.out" --error="$image_dir/build-%j.err" \
    alpine/bin/build_profiling.sh "$PWD/alpine/containers/profiling.def" "$image"
```

Use a different shared image directory if `/projects/$USER` is not appropriate.
The build needs registry and conda channel access from the compute node, fakeroot
support, and adequate temporary disk. These are not yet confirmed. If the build
fails, return the relevant build log excerpt; do not silently change package
versions or switch to Alpine's Bowtie2 module. The actual resolved package list,
recipe, tool versions and SIF SHA256 are saved beside the image on success. The
base image tag and unpinned dependencies are candidates until this first build;
retain the resulting immutable SIF and explicit package list for validation.

Next, verify the exact reference databases (or locate existing copies), then
configure `alpine/site.env` from the example. Run the host-depleted toy smoke
workflow only after reference checks. The scientific target is not implemented
by this build. No production samples should be submitted through `--smoke`.

## Aligner selection and validation (Update 003 revised)

HUMAnN 3.9's packaged aligners can collide with Conda-managed files in
`/opt/bb/bin`. Authoritative Bowtie2 2.5.0 and DIAMOND are installed in
`/opt/bb-aligners/bin` and exposed via wrappers in `/opt/bb-aligner-bin`.
The wrappers invoke absolute paths and prefer the aligner prefix for any
child helper processes. The primary Python environment remains `/opt/bb`.

`smoke.yaml` specifies the MetaPhlAn executable paths and HUMAnN aligner
search directories explicitly. The Alpine profile passes `--cleanenv` to
Apptainer and runs `/opt/bb-aligner-bin/verify-aligners` before both profiling
tasks via the existing upstream `task.ext.reference_check` prelude. The
controller runs the same check before submission. Unexpected PATH resolution,
missing files, checksum differences, or Bowtie2 version mismatch fail the task.

On successful build, retain the two explicit package exports, the actual tool
versions, the SIF checksum, and the `*.sif.aligners.sha256` manifest. DIAMOND
is solver-resolved, not version-pinned before the first build; its binary hash
and actual version are recorded. The installed CLI help is checked for the
requested aligner options. No biological alignment has been tested yet.

Manual inspection (on an allocated compute node, using the image path above):

```bash
apptainer exec --cleanenv "$image" /opt/bb-aligner-bin/verify-aligners
apptainer exec --cleanenv "$image" bash -c 'type -a bowtie2 diamond; command -v python'
apptainer exec --cleanenv "$image" /opt/bb-aligner-bin/bowtie2 --version
apptainer exec --cleanenv "$image" /opt/bb-aligner-bin/diamond version
```

Use a new image filename if an earlier successful image exists; do not overwrite
it. An image built from the original Update 003 lacks the new verifier and
must not be used with this revised smoke configuration. The subsequent toy FASTQ
will test actual index construction, mapping, and translated search; the
current validation is a software and executable identity check only.

## Python compatibility (Update 004)

Use Python 3.12 in `/opt/bb` for HUMAnN 3.9 and MetaPhlAn 4.1.1.
The Update 003 revised build selected the Bioconda HUMAnN `py312` package
while requesting Python 3.10; the launcher was present but its import failed.
A matching issue and the developer's recommendation to use Python 3.12 are
reported at https://forum.biobakery.org/t/humann-installs-for-python-3-12-in-a-python-3-13-environment/8383.
Check both imports using the absolute Python interpreter in isolated mode
right after installation and again in the assembled image, confirming the
modules are under `/opt/bb/lib/python3.12/site-packages`. No copying or
PYTHONPATH workaround is used. The existing aligner isolation, checksums and
CLI checks are unchanged. The Python 3.12 solve and final image still require
validation on Alpine.
