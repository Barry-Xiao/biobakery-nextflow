# Alpine bring-up: single-environment profiling image (Update 005 Revised)

Baseline only. Do not use on raw study FASTQs. All changes remain under
`alpine/`; original bioBakery processes are unchanged.

## Inputs from the successful v3 diagnostic

The verified single-environment diagnostic installed Python 3.12.16,
MetaPhlAn 4.1.1, Bowtie2 2.5.5, DIAMOND 2.2.9, GLPK 5.0 and Perl 5.32.1
from Conda; HUMAnN 3.9 was installed from its official source distribution
with `--bypass-dependencies-install`. Aligner/GLPK file hashes were unchanged
by HUMAnN installation, and small Bowtie2 and DIAMOND blastp alignments passed.
Full profiling, MinPath execution, and production SIF validation remain pending.

Keep the successful diagnostic directory until validation is complete. The build
uses its `conda-explicit.txt` and `humann-3.9.tar.gz` directly (no dependency
re-solving and no source re-download). It also requires the diagnostic success
marker, matching before/after checksums and `pip-freeze.txt` for provenance.
The source SHA256 is the same one checked by the diagnostic script.

From the repository root on Alpine:

```bash
module load slurm/alpine
# Derive and verify an @-free Alpine alias for ACCESS/XSEDE users.
case "$USER" in
    *@*) USER2=".${USER#*@}/${USER%%@*}" ;;
    *) USER2="$USER" ;;
esac
[[ -d "/projects/$USER2" && -d "/scratch/alpine/$USER2" ]] || exit 1
validated="/scratch/alpine/$USER2/bb-one-env.A9QNXT" # use actual successful run
image_dir="/projects/$USER2/biobakery_images"
mkdir -p "$image_dir"
image="$image_dir/profiling-mpa4.1.1-humann3.9-bt2.5.5-diamond2.2.9.sif"
sbatch --job-name=bb_build --account=amc-general --partition=acpu \
    --qos=cpu-normal --cpus-per-task=4 --mem=16G --time=04:00:00 \
    --output="$image_dir/build-%j.out" --error="$image_dir/build-%j.err" \
    alpine/bin/build_profiling.sh "$PWD/alpine/containers/profiling.def" "$image" "$validated"
```

The wrapper stages the two build inputs in local temporary storage and invokes
Apptainer with that working directory. The `%files` section copies them before
`%post`. Do not invoke the recipe directly without staging its inputs. The
base remains `mambaorg/micromamba:2.0.5` (tag, not digest); registry and Conda
package access and available disk space are still required. Retain the SIF and
its SHA256 and exact input lock; this is package-level reproducibility, not a
claim that independent builds are bit-for-bit identical.

## Installation and runtime safeguards

- Fixed `/opt/bb` prefix avoids Perl interpolation of `@` in Alpine usernames.
  Use verified aliases for sensitive host paths; do not canonicalize an alias
  back to an `@` path. The diagnostic used a fixed `/mnt` bind and `/mnt/env`.
- `--cleanenv` does not hide the host home or `.condarc`; use Micromamba
  `--no-rc`, explicit root/cache, and a cache write probe. Explicit lock
  installation does not require channels; use `--override-channels` with
  explicit channel order for any future dependency solve.
- `PYTHONNOUSERSITE=1` and unset `PYTHONPATH`/`PYTHONHOME`; explicitly select
  `/opt/bb/bin` at runtime. Resolve host variables before entering Apptainer.
- Check installed explicit package records against the diagnostic input lock.
- Hash all installed Bowtie2 helpers, DIAMOND and GLPK before and after HUMAnN
  installation. Hashes can differ from the `/mnt/env` diagnostic because
  relocation changes embedded paths; require equality within each build.
- Test Perl Config, Python imports and module paths, CLI versions, helpers,
  MinPath script presence, and real toy Bowtie2 and DIAMOND blastp/blastx
  alignments. Never skip `%test` for a production image.
- The controller and MetaPhlAn/HUMAnN process preludes run
  `/opt/bb/bin/verify-aligners`. The smoke parameters specify MetaPhlAn
  executable paths and HUMAnN aligner directories explicitly.
- Keep the original host `.condarc` unchanged. The two-prefix architecture
  remains a fallback if source installation ceases to be viable. The old
  debug SIF is not suitable for production.

Earlier attempts established why this approach is necessary: Bioconda HUMAnN
3.9 `py312hdfd78af_0` declared `python >=3` but placed its modules under
Python 3.12; Python 3.10 could not import them. The old Bowtie2 2.5.0 Conda
builds conflict with Python 3.12 in one prefix. The Alpine Bowtie2 module need
not match the container version. Source installation bypasses the bundled
aligner overwrite behavior. The `x86-64-v3`/AVX2 Bowtie2 build passed on the
diagnostic node; compatibility on other eligible nodes still needs checking.

## After a successful image build

Retain the image sidecars: source hash, input explicit lock, installed Python
freeze and diagnostic freeze, before/after executable hashes, versions, recipe
and SIF hash. Archive the full validated lock and source separately on
persistent storage if scratch may be purged. Do not delete the successful
diagnostic or old debug SIF before validation.

On an allocated compute node:

```bash
apptainer exec --cleanenv "$image" /opt/bb/bin/verify-aligners
apptainer exec --cleanenv "$image" /opt/bb/bin/python --version
apptainer exec --cleanenv "$image" /opt/bb/bin/humann --version
```

Then verify the exact reference databases, update `alpine/site.env` to the new
image, and run the upstream host-depleted smoke workflow. Full MetaPhlAn,
HUMAnN and MinPath profiling and scientific customizations remain separate
validation steps. The scientific-target YAML is a design record only.
