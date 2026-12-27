# 006C-2: automatic reference preparation and protected pilot integration

Apply on top of 006C-1c, commit all tracked changes, and pull the committed
revision on Alpine. Keep the existing site.env. Production QC, arbitrary
scientific overrides, analysis resume and setup.sh remain gated. The launcher
accepts at most three samples in explicit profiling-only development mode; the
user must supply public/non-sensitive, already cleaned microbial reads. It
cannot infer host depletion from a filename or a sample sheet. Never use
research raw reads for this pilot.

## 1. Check with synthetic tests

```bash
python3 -m pytest alpine/tests/test_automatic_acquisition.py alpine/tests/test_analysis_run.py -q
python3 -m pytest alpine/tests -q
```

The tests simulate the scheduler and Nextflow executable. They do not validate
Nextflow DSL execution, actual scheduler policy, or Apptainer mount behavior.

## 2. Obtain public pilot data, outside production raw data

```bash
project=/scratch/alpine/.xsede.org/YOUR_NAME/PROJECT
repo="$project/biobakery-nextflow"
reads="$project/test_data/humann_demo"
mkdir -p "$reads" "$project/test_sheets"
wget -nc -P "$reads" https://raw.githubusercontent.com/biobakery/humann/v3.9/examples/demo.fastq.gz
gzip -t "$reads/demo.fastq.gz"
sha256sum "$reads/demo.fastq.gz"
sheet="$project/test_sheets/humann_demo.csv"
python3 "$repo/alpine/bin/generate_samplesheet.py" --reads-dir "$reads" --read-type single --output "$sheet"
```

The generator will refuse to overwrite an existing sheet. Inspect any existing
files rather than replacing them. Use a dedicated directory of public reads;
for recursive input trees pass `--reads-root` to declare the full protected
root. Individual input parent directories and resolved alias targets are
protected automatically, but the CSV alone cannot identify a larger raw tree.
Do not rename/remap directories or change checkout, SIF, reads or references
while queued or running.

## 3. Submit ONLY the integration probe

```bash
module load slurm/alpine
bash "$repo/alpine/run.sh" --input "$sheet" --profiling-only --integration-only \
  --reads-root "$reads" --outdir "$project/test_runs" --run-name humann_demo
```

`--outdir` selects an absolute @-free parent; defaults to RUN_ROOT/analysis.
`--run-name` is a safe descriptive prefix; the launcher generates a unique
UTC timestamp and random suffix. All execution and provenance are inside the
new run; existing run directories are never reused. The controller verifies
its committed revision, input snapshots, SIF and reference identity again
when it starts. A changed previously-ready release stops rather than recovers.
If missing or recognized interrupted, it acquires then constructs and seals
before proceeding. Busy, invalid or unrecognized releases fail closed.

The actual configured analysis profile is resolved with `nextflow config` and
checked before a Nextflow task executes inside the profiling SIF. Automatic
Apptainer mounts are disabled, broad BIND_ROOTS not used, and user/admin
home/cwd/hostfs/custom mounts disabled where supported. Explicit binds include
private run (rw), repo (ro), read parents and aliases (ro), release and /db
(ro), and private /tmp and /var/tmp. Only the runtime path variables in the
launcher/controller are overridden, after module loading. The probe checks
readonly flags and staged read identity, reference identity, temp bind
identity, work-dir writeability and `/opt/bb/bin/verify-aligners`. It never
attempts a write to actual reads or the release. It does not read FASTQ
sequences or perform biological profiling. Mount failure stops; inspect the
actual generated .command.run/.command.err and effective config rather than
loosening safeguards. Read-only checks apply to observed mounts, not a promise
against an administrator or concurrent remapping of host directories.

Use the printed run path to inspect `controller-*.out`, `controller-*.err`,
`controller.exit`, `mount-probe/nextflow.log`, `provenance/runtime-env.txt`,
`provenance/nextflow-config.txt`, and
`mount-probe/reports/mount-probe.json`. Expected for the existing v1:
`REFERENCE_REUSE (no acquisition or construction submitted)` and
`LAUNCHER_INTEGRATION_PASSED (no biological profiling; ready reference; read-only mount probe passed)`.

## 4. Only after actual integration and standalone FASTQ validation

For 006C-3, after the direct container MetaPhlAn FASTQ test, use the same public
sheet and omit `--integration-only` for a new explicit profiling-only run.
That launches the existing upstream baseline smoke YAML, not production
scientific parameters. Each run records command arguments, Git revision,
allowlisted site settings, scientific YAML, reference lock and manifest,
SIF fingerprint, software/runtime versions, effective Nextflow config and
Nextflow trace/report/timeline/DAG. The config snapshot plus YAML and command
record the inputs needed to resolve parameters; it is not a complete dump of
all effective scientific parameters. Upstream pipeline_log also reports a
subset of resolved parameters. Full parameter provenance is a later task.
Resume is intentionally disabled until explicit run-identity and cache tests
are complete. Do not resubmit into an old run directory.
