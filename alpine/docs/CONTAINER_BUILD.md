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
