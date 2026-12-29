# 009C-1: managed run discovery and verified independent result import

This is the first execution-integration increment, built on 009B-3. The user
reported 009B-2 tests passed; 009B-3 Alpine test results have not been supplied.
The actual reconstructed baseline is uploaded fdd2f14 plus 009B-1, revised
009B-1-1, 009B-2, 009B-2-1 and 009B-3. No scientific, reference, image, resource,
upstream or biological-processing-version changes. Schema-2 certificates and
schema-1 reuse plans are unchanged. No launcher/controller invocation is added
in this increment; the production/plan-only execution gate remains in force.

## Discovery

`sample_import.plan_for_run(inputs, processing, run_root, target, reads_root,
source_runs=None)` is read-only. Target must be an existing managed executable
integrated run with an immutable input-path inventory and complete sheet.
Inputs must be freshly collected on a compute node using 009B-1 and live site,
image, reference, path and mount preflights must be performed by the caller.
`None` means automatically search direct real directories under `RUN_ROOT`
and direct real directories under its default `analysis/` parent. A directory
is a candidate if it has a sample-manifest directory and valid managed run
identity and path inventory; malformed apparent certificates fail closed.
There is no recursive search, no traversal of directory symlinks, and no
search of Nextflow work/cache or repository paths. Custom nested or external
analysis parents are supplied explicitly; an empty list disables reuse.
Future launcher options: default automatic, `--reuse-from PATH` (repeatable),
`--no-reuse`. These options are **not yet implemented in run.sh**.

All complete candidates for requested samples receive the existing full byte
verification, even when incompatible. For this new entry point only, multiple
fully verified candidates with exactly the same result-manifest SHA256 are
one certified result (same original lineage and required content). Choose
the lexicographically first source path to make the location deterministic.
Different compatible manifest digests remain an error, even when the underlying
native tables happen to agree. The original 009B-3 `plan` default still rejects
all multiple compatible candidates; its new `collapse_identical=True` option
is used explicitly by this layer. No implicit choice between distinct results.

## Independent import

`sample_import.import_plan(plan, inputs, snapshot, here, reads_root,
target_lock_fd=None)` revalidates the current verified snapshot, sheet and
input records. It holds the target's existing controller.lock exclusively
and all selected source-run locks shared, nonblocking, until finished. The
source locks are opened read-only and never created or truncated; missing,
linked, changed or busy locks stop. The future controller may pass its own
inherited target lock descriptor (verified against the existing inode); this
library does not release a borrowed lock. Source/target locks must be observed
by all future pipeline writers and cleanup. Existing controller lock creation
and safe startup/recovery still need integration review; actual cross-node
flock and filesystem behavior have not been tested here.

The entire plan is recomputed under locks and must equal the supplied plan.
Every destination is checked for links and existing files before any copy;
filesystem free space is checked for the required bytes (not a user quota
check or reservation, and no assurance against concurrent space consumption).
Only files in the verified permanent inventory, the original manifest, and
new small provenance are written. Exclusive create, fsync and SHA256 checks
verify independent byte copies. No hard/symbolic links, no reflink assumptions,
no raw FASTQ copies, no SAM/combined profiling FASTQ/work-cache copies. Copies
of native results retain their original certificate bytes and original source
run identity. New `sample_manifests/<sample>/reuse-import.json` records direct
source, original lineage, destination run identity, current raw identity,
plan hash and historical protected roots. It is separate from the immutable
schema-2 inventory and must be preserved as provenance. Subsequent managed
imports validate its identity fields and carry the recorded protected roots
forward; a missing receipt when the certificate's source-run identity differs
from the current run identity is rejected. It is not an independently signed
record or substitute for verifying the original certificate. The current raw
FASTQs are rehashed before certification. The completion marker is published
atomically only after validation; imported certificates remain independently
verifiable by `sample_completion.verify` without the source directory.

Interrupted or failed copying leaves only whatever destination-owned files
have been created, without a completion marker for the unfinished sample.
No overwrite, auto-repair, deletion or rollback of published data. An import
can fail after earlier samples were successfully certified; do not retry over
partial destinations. Recovery and any reattempt policy are later increments.
The helper uses strict paths, checks current and historical raw-root overlaps
(including known aliases), rejects linked destination paths and uses read-only
raw hashing. As with the existing pipeline, locks protect cooperating writers;
this is not protection against arbitrary external filesystem mutations or
unverified mount arrangements. Before actual production use verify read-only
raw binds and actual shared filesystem topology and lock semantics. Raw reads
must never be modified, moved, renamed, truncated, overwritten or deleted.

The library intentionally supports existing `integrated_pilot` executable
snapshot type only at this checkpoint. Plan-only snapshots cannot import.
No production mode has been enabled, and existing integrated-pilot runs have
not automatically acquired sample certificates. Live preflight and wiring are
next. Keep the gate until actual controlled execution is verified.

## Validation

```
python3 -m pytest alpine/tests/test_sample_import.py -q
python3 -m pytest alpine/tests/test_sample_reuse.py \
  alpine/tests/test_sample_completion.py alpine/tests/test_sample_identity.py \
  alpine/tests/test_analysis_resources.py alpine/tests/test_profile_handoff.py \
  alpine/tests/test_taxonomy_replay.py alpine/tests/test_functional_tables.py -q
python3 -m pytest alpine/tests -q
```

Local: 21 new import tests passed, then 92 previous targeted tests and 36
subtests passed separately. Combined invocation reached local execution limit
before finishing; no failure was observed in its partial output. Full repo
regression and actual Alpine tests not run. Tests use existing PE/SE synthetic
certificates, check no raw/source mutation (excluding filesystem-managed
atime), bounded discovery, explicit/no reuse, independent copies, duplicate
lineage and distinct conflicts, source and target lock contention, inherited
lock handling, source changes, missing or linked locks, output collisions,
linked destination/raw safety, historic path protection, corrupted metadata,
changed plans, disk-space refusal, interrupted import, repeated import after
synthetic original source removal, missing reuse receipt, and plan-only gate.
No real reads or Slurm/Nextflow/Apptainer jobs were run.

## Next 009C increments (not implemented here)

- 009C-2: executable run snapshot/launcher options and controller integration,
  on controlled public/synthetic data first. Collect current raw identities
  before work, validate mount/live configuration, hold safe controller locks,
  discover/import reusable samples and dispatch only pending samples. Extend
  sample certification for the actual execution mode. No raw writes.
- 009C-3: mixed reused/new (including all-reused and none-reused) cohort
  aggregation from validated certificates. Existing report/table functions
  assume current task traces and work paths: refactor to consume preserved
  per-sample evidence rather than fabricate traces or rerun biology. Regenerate
  complete requested-order QC/taxonomy/functional tables.
- 009C-4: explicit recovery/resume, dependency-aware sample/run cleanup and
  storage accounting. Only verified pipeline-owned temporary files can be
  removed; keep permanent results, import receipts, raw and clean data,
  markers and reference data. Validate cross-node locking and mount semantics.
  Only enable five-sample full-depth research benchmark after controlled
  execution and recovery/cleanup checks pass; full 86-sample cohort follows
  benchmark and resource tuning.

009C-2 extends the managed executable snapshot modes with `analysis_test` and
wires discovery/import into the explicit non-sensitive execution-test
controller. See `009C-2-analysis-execution.md`; production remains gated.
