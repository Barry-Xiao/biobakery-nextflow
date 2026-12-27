# 006C-1: unified launcher preflight (development gate)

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
