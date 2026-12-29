# 009B-1: sample input and biological processing identity

Baseline: `fdd2f14` (009A-2 ACCESS fixture correction). This increment is a
standalone foundation, not an executable full-depth workflow. It adds no
launcher switches, Slurm jobs, output files to existing runs, reference
changes, container changes, or upstream modifications. Existing plan-only
and public-data pilot gates remain unchanged. Do not use these helpers to
certify a result or submit research data yet.

## Agreed compatibility policy

The unit of future reuse is a whole completed sample. Sample input identity
requires the same sample ID, assay (mgx), PE/SE layout, and SHA256 of the
original compressed file bytes in their R1/R2 roles. The digest also includes
file lengths. Different sample order, cohort membership, input location,
filesystem/inode and timestamps do not invalidate a compatible sample across
runs. Recompression changes the exact bytes and is conservatively incompatible.
Hashing does not establish FASTQ format validity; existing biological input
validators still apply. File paths and metadata are retained as provenance,
not as cross-run reuse criteria.

Processing compatibility requires the same biological processing version,
exact hashes of the two science profiles (`preprocessing-pilot.json` and
`functional-pilot.yaml`), both actual verified SIF hashes, reference version,
reference lock hash and sealed database manifest hash. Exact science-profile
bytes are conservative: even a nonbiological edit to these files changes
compatibility. Do not edit frozen science files merely to tune resources.
Reference identity uses the sealed manifest, not a directory name or marker
alone. This policy does not replace the reference manager's integrity checks.

**No computational resource settings are reuse keys**, including CPU/thread
count, memory, time, QoS, queue size, concurrency and submission rate. Git
commit, code audit hashes, paths, run names, cohort size and downstream
aggregation code are not reuse keys either. Actual resource settings, tool
commands/threads, effective configs, runtime versions and Git revision must
still be recorded for reproducibility during execution. Different threads are
not a guarantee of bitwise-identical results, especially given the documented
HUMAnN 3.9 nucleotide coverage-order dependence. Do not automatically rerun
samples solely because thread counts were changed.

## Biological processing version

`alpine/conf/biological-processing-version.txt` starts at `1`. This is an
explicitly maintained positive integer string, distinct from Git commit,
reference version, tool version, pipeline release, and identity schema version.
Increment it intentionally when a change could alter native sample-level
biological processing (e.g. read filtering, pair/orphan handling, profiling
stream order/identifiers, alignment logic, effective scientific options).
Review upstream modules and externally invoked scripts/configs as well as the
Alpine wrapper. Do not increment merely for scheduler/resource tuning,
launcher, logging, error handling, tests, documentation, or downstream
aggregation-only changes. A version bump is not a substitute for the separate
science, image and reference hashes. If biological impact is uncertain,
resolve it explicitly before reuse; do not silently classify a change.

The code audit hashes every tracked regular repository file, including upstream
code, and records the Git commit. It requires a clean tracked working tree and
a stable commit before/after hashing. This is an audit, not a proof that every
external dependency is tracked or that the tree was immutable throughout a
run. 009C must bind the relevant runtime commands, software and scientific
configuration snapshots to execution. The audit does not automatically decide
when the biological version changes. A Git change alone is not incompatible.

## Helper API (no standalone production CLI)

`alpine/bin/sample_identity.py` uses Python 3.9+ stdlib and the existing local
preflight, analysis-run and database-manager helpers. It performs no writes.

- `collect_inputs(sheet, reads_root)` applies existing full-depth sample-sheet
  and path checks and returns input records keyed by sample ID. Each file is
  streamed in bounded memory, using its lexical @-free path (no rewriting to
  physical @ paths). Each record has schema version, sample, assay, layout,
  role-keyed read digests and lengths, `input_identity`, and role-keyed file
  provenance (logical path, device, inode, size, nanosecond mtime/ctime, hash).
  File descriptor and path metadata are checked before/after hashing; reject
  empty/special files, duplicate inodes, sheet drift and observable file drift.
  Ordinary symlink aliases are supported as in the existing launcher; output
  and mount protection still requires the usual full launcher preflight.
- `check_metadata(record)` is a cheap within-run drift check, not content
  verification. `verify_unchanged(record)` rehashes the original reads and
  checks file identity and metadata against the initial record. Use before
  certifying completion. This is deliberately stricter than comparing two
  independent runs, where identical bytes at a different path are compatible.
  Observations cannot prove immutable contents between checks. Keep raw reads
  read-only, as already required; do not treat these checks as a filesystem
  locking mechanism.
- `processing_record(version, science, images, reference)` constructs the
  compatibility record from already verified identities. `processing_from_snapshot`
  reads an existing integrated-pilot or analysis-plan snapshot, checks the
  existing run identity, frozen science hashes, ready reference status and
  manifest digest, and the recorded image hashes. It reads the tracked version
  and records a code audit separately. This function is not a live SIF or
  reference validator; the current launcher preflights remain required.
  A plan-derived identity is only a prospective identity, not evidence that
  processing occurred. It cannot certify a completed sample.
- `validate_input` and `validate_processing` recompute canonical schema-1
  fingerprints and reject invalid records. `compatible` validates both pairs
  of records and compares their compatibility keys. It does not inspect any
  biological result files or authorize reuse.

All fingerprints use the existing canonical JSON encoding (sorted keys,
indentation 2, final newline, no NaN) and SHA256. Schema versions are checked
strictly. Record structures are not the final sample completion manifest.

## Operational considerations

Raw file hashing must occur on compute nodes in the future execution path,
not in `--plan-only` or on login nodes. Initial collection and final
verification require one full compressed-byte read each. Per-file metadata
checks are cheap but not an alternative to hashes. A future compute workflow
can distribute sample hashing; benchmark actual I/O before tuning. This
increment does not choose a new scheduler allocation or storage policy.
No real FASTQs were hashed in local validation.

## Validate 009B-1 on Alpine

Apply the patch over 009A-2 and commit/push/pull as usual. Use the verified
absolute @-free checkout path. Run only synthetic tests; they use the existing
`fixture_paths.safe_temporary_directory` helper, including fallback away from
an unsafe TMPDIR. No site.env change, reference preparation, SIF rebuild,
Nextflow execution or Slurm submission is needed.

```bash
python3 -m pytest alpine/tests/test_sample_identity.py -v
python3 -m pytest alpine/tests -q
```

Expected new suite: 15 passed. Includes PE/SE, subset/order independence,
exact gzip-byte hashes, recompression, same-size mutation, moved files,
ACCESS alias, swapped mates, duplicate inode, invalid sheet, FIFO/empty file,
mutation/replacement during hashing, malformed identity/schema, science/image/
reference/version invalidation, and a synthetic ready snapshot that proves
resource and documentation-only Git changes leave compatibility unchanged.
The snapshot fixture is not a real sealed reference or biological validation.

## Next increments

009B-2 must inventory actual permanent outputs and preserve per-sample
validation evidence from existing preprocessing, handoff, taxonomy and
functional validators, including the task commands/work-directory evidence
before cleanup. Bind a versioned result manifest and its checksums to an
atomic completion marker only after all sample-specific checks pass. Do not
infer per-sample completion from cohort success alone.

009B-3 must explicitly inspect selected previous runs, verify completion and
result integrity, detect conflicts and classify compatible/pending samples.
009C must wire these foundations into controlled full-depth compute-node
execution, snapshot version/audit/resources before processing, verify original
inputs again before publication, enforce protected paths/mounts, support safe
recovery, and regenerate aggregation for the complete requested cohort.
Until those are implemented and validated, the five-sample benchmark and
86-sample cohort remain gated. Native HUMAnN outputs remain preliminary.

### Local validation record

15 new identity tests and 19 existing targeted tests (7 resource, 3 fixture
path, 9 pilot selection) passed. The full regression invocation exceeded the
local execution limit during the existing controller simulation, after the
seven resource tests passed; no full-suite pass is claimed. Alpine validation
remains pending. No real data or runtime execution was tested.

The revised 009B-1-1 resource-test patch documents a static Alpine queue
ceiling in `009A-2-analysis-planning.md`. It does not change biological
processing version or sample compatibility.
