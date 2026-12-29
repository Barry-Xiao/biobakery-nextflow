# 009B-3: explicit previous-run sample reuse planning

Baseline: 009B-1, revised 009B-1-1, 009B-2 and 009B-2-1. The user reports
009B-2 tests passed on Alpine. This increment adds a read-only library and
synthetic pytest tests; it does not change the launcher, controller, existing
execution gate, processing version 1, certificate schema 2, scientific settings,
reference locks, software, resource defaults, or upstream code.

## Contract

`sample_reuse.plan(inputs, processing, source_runs, target_run)` returns a
JSON-compatible plan in memory. `inputs` is the dictionary of current sample
records from `sample_identity.collect_inputs` (fresh compute-node hashes of
original compressed FASTQs). `processing` is the current verified biological
processing record, not the surrounding snapshot dictionary. `source_runs`
is an explicit list/tuple of normalized absolute @-free prior run paths (empty
means no reuse); `target_run` is the distinct intended new run directory.
There is no automatic search, filesystem output, import, deletion, scheduling
or command-line switch. Plan-only mode remains unchanged. The caller must
perform existing live reference/image preflights, full protected raw-root and
writable-directory checks and hold appropriate locks. This library performs
additional overlap checks, not a substitute for those preflights.

Each requested sample is evaluated against each explicitly selected source:

| Source state | Planner action |
|---|---|
| No sample certificate directory | Missing; process anew unless another source qualifies |
| Directory exists but no completion marker | Incomplete; never reuse or repair; process anew unless another source qualifies |
| Schema-2 complete, integrity valid, identities compatible | Eligible |
| Schema-2 complete, integrity valid, identities incompatible | Report differing compatibility fields; process anew unless another source qualifies |
| Marker exists but any certificate/required output is invalid | Stop; return no plan |
| Multiple eligible certificates for a requested sample | Stop; require explicit source selection |

A missing marker is incomplete by definition; absent independent history, the
planner cannot distinguish interrupted publication from a previously removed
marker. No existing files are modified in either case. An explicitly selected
source run must be a real existing directory; a missing run path is an error,
not a missing sample. Linked certificate paths and hard-linked required files
are rejected by the existing verifier. Duplicate/overlapping source runs,
including resolved aliases, and source/target overlap are rejected. Multiple
sources are supported for disjoint samples, but even byte-identical compatible
certificates for the same sample require explicit selection; no implicit
priority. Only requested samples are inspected, not unrelated certificates in
a prior cohort. Source roots are not scanned or changed. All complete candidates
for each requested sample are fully verified, even if their processing identity
will be incompatible. This fail-closed behavior distinguishes corruption from
an ordinary incompatibility; it may cost additional I/O.

The existing `sample_completion.verify` checks the marker, manifest, schema,
exact permanent inventory, effective HUMAnN log and every required file hash.
No SAM, combined profiling FASTQ, old Nextflow work/cache, old raw input or
old repository checkout is needed. Current input records and processing
identity are validated with the 009B-1 functions; CPU/thread counts, Git commit,
resources and scheduling settings remain provenance only. Changed input bytes,
layout, processing version, scientific profiles, container or reference
identity cause incompatibility. The current inputs are checked for metadata
drift before and after planning; the fresh full raw hash is the caller's
responsibility and not repeated here. Previous raw paths are also checked for
run overlap even if they no longer exist. No original reads or their source
directories may be changed, moved, removed or written to by any operation.
Logical path spelling is preserved; resolution is used only for safety checks.

## Returned plan

Schema 1 of the *reuse plan* (independent of the processing and certificate
schemas) contains the target path, selected source paths, current processing
identity, `samples` keyed by ID, `reused` and `pending` lists, and `plan_sha256`
(the canonical JSON SHA256 excluding that field). Each sample contains its
current input identity, action (`reuse` or `process`), candidate reports and
selected candidate or null. Verified complete candidates record the original
source run lineage, certificate manifest SHA256, input and processing hashes,
file count, required byte count and incompatibility reasons if any. Sorting
makes plans independent of sample-sheet or source-list ordering. The selected
candidate's source directory may differ from its original recorded run name
when the result has been relocated. The byte count is the required manifest
inventory, not a forecast of total disk use.

This is a point-in-time plan, **not authorization to skip tasks**. 009C must
revalidate current inputs, processing, source certificate/hash and output
integrity at import under the appropriate locks, check available space and
all destinations, copy only verified permanent files into a new pipeline-owned
run without overwriting anything (never symlink/hardlink raw inputs or reuse
outputs as writable working files), verify imported bytes, preserve original
lineage and publish a new destination certificate only after validation.
If state changes, fail closed. Do not rely on the plan hash for authentication
or on metadata checks as proof against arbitrary concurrent changes. An old
source run must not be removed during import; the destination must be
self-contained before downstream use. Cohort-level QC, taxonomy and functional
outputs must be regenerated for the entire requested set. Actual import,
resume, concurrent locking, cleanup and mixed reused/new execution are not
implemented here; those require 009C and Alpine validation. No raw reads may
ever be cleaned up; only verified pipeline-owned temporary outputs are eligible
for future dependency-aware cleanup after certification.

## Validation

```bash
python3 -m pytest alpine/tests/test_sample_reuse.py -q
python3 -m pytest alpine/tests -q
```

24 new synthetic pytest cases cover PE/SE/mixed and subset order independence,
no sources, missing/incomplete samples, relocated reads and results, missing
historical raw paths, input and processing incompatibility, disjoint and
conflicting sources, compatible plus incompatible sources, missing/corrupt
required outputs (including same-size), malformed/unknown/linked markers,
corruption even when incompatible, missing source runs, linked certificate
roots, direct and alias-based overlaps, historical raw protection and current
input drift. A read-only inventory test checks synthetic raw and source bytes,
paths, inodes, permissions and mtime/ctime before and after planning (excluding
filesystem-managed atime), without the old profiling staging or Nextflow cache.
These are synthetic fixtures using real schema-2 publication and verification
libraries, not biological tool executions. No Slurm, Nextflow or Apptainer job
was submitted. No real raw data were touched.

## Subsequent 009C-1 extension

See `009C-1-sample-import.md` for bounded managed-run discovery, opt-in
collapse of fully verified byte-identical certificates, and locked independent
imports. This does not change the default behavior of `sample_reuse.plan` or
activate execution, resume or cleanup in the launcher.
