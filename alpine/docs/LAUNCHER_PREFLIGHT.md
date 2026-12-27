# Unified launcher preflight (006C-1 baseline)

**006C-2:** The preflight-only interface below remains available. For the new
controller, automatic reference preparation and mount probe, see
[PILOT_INTEGRATION.md](PILOT_INTEGRATION.md). The description below concerns
preflight-only mode, not the new explicit profiling-only modes.

This update implements **inspection and routing only**. It does not submit any
Slurm job, run the reference preparation workflow, or execute sample analysis.
The old `SAMPLE.csv --smoke [--resume]` entry point is deliberately gated until
006C-2 reconnects the smoke controller with validated read-only references.
Do not call the old controller directly as a workaround. The final production
sample-sheet-only interface is not enabled yet.

## Alpine check using an existing release

Apply 006C-1 on top of 006B-3. Keep the existing `alpine/site.env`, including
`DB_ROOT`, `DB_VERSION=v1`, `RUN_ROOT`, `PROFILE_SIF` and its `.sha256` sidecar,
Slurm and Nextflow settings, and existing `BIND_ROOTS`. No automatic setup or
config overwriting is performed. Legacy individual DB paths are ignored by
this check. Use the verified absolute @-free repository alias, and an existing
sample sheet with absolute read paths. Prefer a small non-sensitive, already
host-depleted test data set for continuity with the later smoke test.

```bash
module load slurm/alpine
repo=/scratch/alpine/.xsede.org/YOUR_NAME/PROJECT/biobakery-nextflow
cd "$repo"
python3 -m unittest discover -s alpine/tests -p test_launcher_preflight.py -v
bash "$repo/alpine/run.sh" --input /absolute/path/samplesheet.csv --preflight-only
```

Expected for a sealed v1: a JSON report with `mode: preflight_only`,
`action: reuse`, `reference.state: ready`, all five components `valid`, the
existing lock and manifest fingerprints, sample count, SIF path and SHA256,
and `LAUNCHER_PREFLIGHT_PASSED`. Nextflow and Apptainer version output is on
stderr. This marker means preflight succeeded, **not** that biological profiling
or reference preparation was run. If a failure occurs, save the exact error;
do not delete or rebuild any existing reference data.

## Generate a native sample sheet (006C-1a)

The packaged local generator requires only Python 3.9+. Use an absolute @-free
Alpine alias for the input directory and output CSV. Use a directory containing
only the intended reads, preferably a small, already host-depleted, non-sensitive
pilot dataset for later smoke profiling. Choose the real read layout explicitly:

```bash
python3 "$repo/alpine/bin/generate_samplesheet.py" \
    --reads-dir /absolute/path/reads --read-type paired \
    --output /absolute/path/pilot.csv
# Use --read-type single for single-end sequencing instead.
python3 "$repo/alpine/bin/check_sheet.py" /absolute/path/pilot.csv
bash "$repo/alpine/run.sh" --input /absolute/path/pilot.csv --preflight-only
```

The legacy `make_samplesheet.sh FOLDER PE|SE [OUTPUT.csv]` entry point delegates
to the same generator; upstream `bin/build_samplesheet.py` is unchanged.
The native columns are `sample,assay,read_1,read_2` with assay `mgx` and empty
`read_2` for single-end. Input `.fastq.gz` and `.fq.gz` (including uppercase
extensions) are supported, with default paired names `_R1/_R2`, `_1/_2` and
optional `_001`. Single-end sample names use the full filename stem. Inspect
the assignments before using the sheet. Optional `--recursive` and
`--pair-regex` (named `sample` and `mate` groups) support other directory and
filename conventions. Standard multi-lane inputs must be merged separately.
The generator refuses incomplete pairs, duplicate assignments or file identities,
empty/broken files, invalid sample IDs, obvious pairs in single-end mode, and
existing output files. It preserves the supplied absolute aliases; an @ in a
path is warned about rather than silently rewritten. It neither checks sequence
contents nor merges lanes; it does not submit jobs or touch databases.
The generator only lists directories and checks input-file metadata; it never
opens FASTQ contents. Specify an output CSV **outside the raw-data directory
and all its subdirectories**. Both the CSV and its temporary publication file
are confined to the external output parent. Output locations inside the input
tree, including ordinary symlink aliases, are rejected before writing. Existing
outputs are never overwritten. Directory access times may be updated by the
filesystem during scanning. Keep raw data read-only when possible, and do not
change input or output directory mappings while the command runs.

Run the package tests with:

```bash
python3 -m unittest discover -s alpine/tests -p test_generate_samplesheet.py -v
python3 -m unittest discover -s alpine/tests -p test_launcher_preflight.py -v
```

On Alpine, the default Python temporary directory can contain the ACCESS/XSEDE
username with an @. Synthetic tests use a shared fixture helper that preserves
safe aliases and falls back to a writable `/tmp` or `/var/tmp` when the default
is unsafe. This affects only test fixtures, not production path validation.
For an explicit test-only override, use `TMPDIR=/tmp TEMP=/tmp TMP=/tmp`
before the Python test command. Both unittest and pytest are supported.

The integration regression exercises generated PE and SE sheets with mocked
host tools and a missing synthetic reference release; no Slurm submission is
permitted. The real Alpine preflight must still be checked against the sealed v1.

## Routing contract

| Manager state | Reported action | Current behavior |
|---|---|---|
| `ready` | `reuse` | Verify metadata/receipts, no writes to reference release |
| `missing` | `prepare` | Report only; no directories created in DB_ROOT |
| `preparing` | `resume_preparation` | Report only; no stage mutation |
| `finalization_pending` | `resume_preparation` | Report only; no resealing |
| busy | none | Stop with original error (exit 4) |
| corruption, unknown state, lock mismatch, disabled preparation | none | Stop with error (exit 2) |

The manager is the authority for reference states. Its existing lightweight
status verifies published metadata, inventories and receipts; recognized
unregistered bundles may require full hashes by design. A full reference
verification remains available with `database_manager.py ... verify`.
No database release, manifest, readiness marker, reference lock or software
lock is written by the launcher. Existing status locks are opened read-only.
A read-only ready DB_ROOT is supported. A missing DB_ROOT is checked for a
writable existing ancestor, not created.

## What is checked

- Trusted local `site.env` is present; settings are not rewritten. Required
  site paths are normalized, absolute, @-free, and separated from the Git
  checkout, SIF and each other as applicable. The sample-sheet path also uses
  a safe absolute alias. `BIND_ROOTS` directories must be accessible.
- Existing `check_sheet.py` checks CSV structure, sample IDs and local read
  paths; it does not inspect FASTQ contents or establish host-depletion.
- Host Python >=3.9; configured and actual Nextflow 25.10.2; Alpine `acpu`
  with `cpu-normal`/`cpu-long`; positive CPU/queue counts; module and command
  availability. Actual account entitlements and memory/walltime scheduling
  are not queried here. Analysis controller settings are not tuned here.
- Full profiling SIF SHA256 compared with the existing sidecar. This verifies
  local image bytes, not actual tool execution or compatibility with a new SIF.
  The latter is tested inside containers in 006C-2/3.
- Module defaults for `NXF_HOME`, `NXF_TEMP`, `NXF_WORK` are overridden **after**
  loading modules. A private temporary directory under RUN_ROOT is used for
  the version check and removed on exit; RUN_ROOT itself can be created if
  absent. No persistent Nextflow cache or work directory is changed.

The checks describe a point-in-time status, not a reservation of the release.
006C-2 must recheck before preparation and analysis, coordinate concurrent
controllers with appropriate locking, separate acquisition from construction
budgets (006B-3 measured local-source construction), derive paths from the
locked release, enforce read-only `/db` binding, and archive provenance. A
valid reference should be reused independently of Nextflow resume/cache.
006C-3 will perform the actual biological smoke test. Do not run raw study data
until the production preprocessing and scientific profile are implemented.
