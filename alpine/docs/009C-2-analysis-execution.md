# 009C-2 — Controlled sample execution integration

**010A update:** For the now-enabled production-mode entry point, see `010A-production-benchmark.md`. This document describes the earlier development checkpoint.
**009C-3 update:** The controlled execution route now continues from the sample-only checkpoint to certified cohort aggregation. See [009C-3](009C-3-cohort-aggregation.md) for the final output contract and success marker. The original sample summary remains unchanged.

## Scope and gate

The launcher now has an **explicit non-sensitive public/synthetic execution-test
mode** (`--analysis --execution-test`). It uses the integrated preprocessing and
native profiling science, the 009A resource configuration and the existing
containers/sealed reference release. It is not production execution. Do not
use study raw reads yet. `--analysis --plan-only` remains nonexecuting, and
`--analysis` without an explicit submode remains rejected. No resume, recovery,
automatic cleanup, or cohort aggregation is added in this increment. The prior
pilot interfaces are unchanged. Processing version remains 1; certificate
schema remains 2. No upstream source files were edited.

## Controlled Alpine validation

Use a clean committed checkout via its verified absolute @-free Alpine alias,
existing site.env and actual public/synthetic FASTQs (PE and SE are supported).
The explicit reads root must contain all FASTQs and must not overlap the
repository, run, cache or reference paths. Use an existing validated v1 release
when possible. No additional reference download or SIF build is necessary if
ready; the existing automatic preparation route still applies if missing.

```bash
python3 -m pytest alpine/tests/test_analysis_execution.py -q
python3 -m pytest alpine/tests -q
```

Only after tests pass, use a small non-sensitive sample sheet, ideally two
samples (one PE, one SE) that were already successful in the integrated pilot.
Do not use the 86 study samples. No assumption about their biological results
or file paths is made here.

```bash
bash "$repo/alpine/run.sh" --input "$public_sheet" --analysis --execution-test \
  --reads-root "$public_reads" --resources "$resources" --no-reuse \
  --run-name execution_test_first
```

After the first controller succeeds, run the same command with a new run name
and without `--no-reuse` (automatic discovery), or use `--reuse-from "$first_run"`.
The second run should import all matching samples, and should not launch
preprocessing or profiling. For mixed reuse, make a public sheet containing one
previously certified sample and a new public sample and rerun. `--reuse-from`
may be repeated; it excludes automatic discovery. It cannot be combined with
`--no-reuse`. No reuse option is accepted in plan-only or legacy pilot modes.

The launcher creates a new immutable `analysis_test` run snapshot and an empty
independent controller lock, using the existing random unique run path. The
controller opens the lock without truncating it and rejects preexisting state
or linked snapshot/lock files before executing this mode. It uses actual live
image/reference checks, path overlap checks and read-only mount probe. Raw
fingerprints are collected on the controller compute node, not at submission.

## Execution contract

* Full original samplesheet, original raw-path inventory and resource/science
  files remain immutable. The reuse-source selection is snapshotted as
  `execution-options.json` (`null` auto, `[]` no reuse, list explicit sources).
* `execution-plan.json` contains the run identity hash, input and processing
  identities, source decisions, pending sheet hash, and a canonical checksum.
  `pending-samplesheet.csv` preserves requested order for pending samples; it
  is header-only if all samples can be reused. Both files are created only
  once. They are not authorization to resume an interrupted run.
* Existing 009C-1 importer revalidates the plan under the inherited controller
  lock and source locks, independently copies verified permanent outputs and
  retains original manifests and reuse receipts. All-reused runs skip the
  preprocessing and profiling phases (the live mount probe still runs).
* Pending-only preprocessing uses existing `preprocessing.nf` with
  `--sample_only true`: it retains original QC/clean streams, produces handoff
  files, and suppresses only the cohort report task. The helper verifies the
  pending handoff and writes a derived profiling sheet. The existing upstream
  bioBakery workflow uses the generated analysis resource config and original
  functional-pilot parameters. Both MetaPhlAn profiles and native HUMAnN
  outputs use the same verified combined clean input.
* Upstream merge processes may still run on the pending subset. Their outputs,
  SAMs and other nonpermanent published files stay under
  `pending-profiling-results/`, **not** the final `results/` directory. Only
  exact native per-sample MetaPhlAn profiles, mapping, replay report and native
  HUMAnN tables are independently copied to permanent paths. Existing
  `sample_completion.publish` verifies each against actual task outputs,
  native validators, QC/handoff evidence and original raw identity, then
  writes schema-2 markers. Failed validation does not publish a completion
  marker for that sample. No automatic deletion of staging or failed files.
* `sample-execution-status.json` is created only when all requested certificates
  are verified, with requested-order sample inventory, reused/processed IDs,
  certificate hashes, plan digest, `status: samples_certified` and
  `cohort_aggregation: not_run`. The final marker is
  `ANALYSIS_EXECUTION_TEST_SAMPLES_PASSED`. Neither means the complete cohort
  has been aggregated or a production analysis is released.

Inspect controller exit, `controller-*.out` and `controller-*.err`,
`execution-plan.json`, `sample-execution-status.json`, and both phase traces.
Check that the full original sheet and raw FASTQ identity are preserved, that
only pending IDs appear in the new task traces, and that all certificates are
valid. On failure preserve everything, including task paths, and report logs;
no rerun over a partial destination. Failure of an entire Nextflow phase does
not currently salvage its successful sibling tasks. 009C-4 will address this.

## Safety and limitations

Raw reads are never modified, copied, renamed, moved, overwritten or deleted
by this increment. Raw mounts are read-only; input byte hashes and metadata
are checked before and after processing/reuse. Read-only source imports remain
independent. The path checks rely on trusted site configuration and managed
private run directories, and cannot protect against unrelated external
writers or privileged filesystem changes. File access timestamps may change
as a consequence of reading. No automatic intermediate cleanup is enabled.
Upstream pending-only profiling outputs intentionally occupy extra temporary
space for this validation increment; 009C-4 handles dependency-aware cleanup.

009C-3 will regenerate complete requested-cohort QC/MultiQC, taxonomy and
functional tables from actual per-sample certified evidence, without relying
on missing historical task caches or treating pending-only joins as final.
009C-4 will implement controlled recovery and cleanup before the research-data
gate is lifted. The existing HUMAnN 3.9 coverage limitation remains documented.

The pytest fixtures simulate small PE/SE results and the real command routing
with mocked Slurm/Nextflow boundaries; they do not parse Nextflow DSL or run
Apptainer, aligners or real data. Verify the real controller, effective configs,
read-only mounts, trace paths and outputs on Alpine with the above public-data
smoke validation. Do not interpret passing synthetic tests as live execution.
