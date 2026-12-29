# 009B-2: native sample completion and integrity

Baseline: 009B-1 plus **revised** 009B-1-1 resource patch, followed by
009B-2 and its retention correction 009B-2-1. No scientific
parameter, resource default, software, reference lock, biological processing
version, upstream module or launcher change. This increment is a standalone
library foundation: no new command-line switch or enabled full-depth mode.

## Contract and actual paths

A sample can be certified after its own QC, MetaPhlAn and HUMAnN tasks complete
and their outputs are published. Other samples need not be finished, and
cohort-level aggregation does not determine native sample completion. This
is a library contract, not a claim that the current workflow schedules or
publishes individual certificates as tasks finish. 009C must implement that
integration, including behavior after failed phases and recovery.

Required paths are relative to the existing run directory:

- `results/preprocessing/per_sample/<sample>/read_accounting.json`, all clean
  FASTQs and the QC reports/commands (FastQC, fastp, Bowtie2). PE always has
  R1/R2/orphan1/orphan2, including compressed zero-read orphan files; SE has
  only R1. Raw FastQC reports exist for each raw mate; clean FastQC HTML/ZIP
  are required only for streams with positive counts. A zero-total-clean-read
  sample cannot complete; ordinary QC warnings do not exclude it.
- `results/metaphlan/mpa_vJun23_CHOCOPhlAnSGB_202403/` contains the native
  `_profile.tsv`, `_research.tsv`, `_research.json` and `_bowtie2.tsv` files.
  Neither the uncompressed SAM nor the compressed SAM in
  `results/metaphlan/bzip/` is a permanent native-completion requirement.
  Both are temporary under the agreed default retention policy. This change
  does **not** suppress their existing publication or delete either variant.
- `results/humann/humann_v37/main/` contains all three original versioned
  native tables (genefamilies, pathabundance, pathcoverage). All three are
  mandatory despite the upstream pathcoverage output being optional.
- `sample_manifests/<sample>/humann-effective.log`, copied from the exact
  completed HUMAnN task, with checksum. The manifest embeds the original
  per-sample handoff and replay evidence, trace records, actual task command
  strings, clean counts, QC warnings, and effective HUMAnN settings. This
  directory also contains `result-manifest.json` and `SAMPLE_COMPLETE`.

Derived CPM, regrouped KO/EC/reaction tables, MultiQC, merged matrices and
other cohort outputs are deliberately not native-completion requirements.
They must be regenerated for the final requested sample set. The temporary
combined profiling FASTQ, Nextflow work directories and raw FASTQs must be
available during certification (including final raw input rehash), but are
not needed for a later certificate integrity check. This is not authorization
to delete any data now. Original raw reads and clean FASTQs are permanent
protected data; the raw reads must never be modified or removed. See the
retention and cleanup contract below. The manifest inventory is a required reuse subset, not an
assertion that every file in an entire run has been certified.

## API and verification

`sample_completion.publish(run, input_record, initial_snapshot, here)` is for
a trusted future compute-node caller under the existing exclusive run lock.
The caller must collect the input and processing identities **before** work,
keep the immutable input and configuration snapshots, run the existing live
container/reference preflights and path/mount protections, and finish the
sample's tasks and publication before calling. This helper does not implement
those orchestration requirements or prove the timing of the supplied initial
record. Do not retroactively certify existing pilots by collecting their
initial records after the fact. Currently only an `integrated_pilot`
snapshot is accepted; plan-only snapshots are rejected. Future execution-mode
support is deliberately deferred to 009C.

Publication revalidates the run snapshot, matches the raw paths/layout to
its original sheet, checks the actual QC trace and command, and confirms the
published QC evidence matches the successful task. It uses the existing
`profile_handoff.accounting` and `handoff` checks and compares the published
clean hashes and combined profiling FASTQ hash against the handoff record.
Both profiling tasks must refer to the same actual staged combined input,
and HUMAnN must have used the matching MetaPhlAn prescreen profile. The
existing MetaPhlAn dual-profile validator is now available as a read-only
`validate` function; its original CLI and report creation remain unchanged.
The profiling command parser is shared with the existing handoff verifier.
The replay report, processed-read count and native MetaPhlAn files are
checked; HUMAnN native tables are checked with `functional_tables.table`,
and `verify_log` verifies the effective scientific options. Published
profiling bytes are compared with the actual completed task outputs. The
raw inputs are rehashed before publication, and observable output drift is
checked immediately before the completion marker. The exact trace names and
staging assumptions reflect the current workflow, not future resume/retry
semantics. Multiple trace records for one sample task are rejected, even if
one completed; 009C must explicitly address retries and cached tasks.

This reuses the agreed native validators, not an independent reanalysis or
full new contamination screen, FastQC interpretation, SAM decompression or
HUMAnN read-count verification. HUMAnN input identity is verified, not an
independent processed-read counter. The known HUMAnN nucleotide subject
coverage order-dependence and preliminary biological interpretation remain
explicit in every certificate. Effective commands and trace resource fields
are retained as provenance but do not become compatibility keys. Full run
settings and config snapshots remain in the existing run provenance; 009C
must ensure they are archived with the run. Current per-sample repeated code
snapshot hashing and large output reads should be benchmarked before tuning.

`result-manifest.json` schema 2 embeds input and biological processing
identities, source run name and run-identity hash, code audit, validation
evidence, and an exact required relative-file inventory (size + SHA256).
Exclusive sample directory creation prevents concurrent overwrite. JSON
files are atomically written and fsynced using the database manager helper;
`SAMPLE_COMPLETE` binds the manifest SHA256 and is written last. Interrupted
publication leaves an incomplete directory; no auto-delete, overwrite or
repair. Investigate and recover explicitly in a later controlled workflow.
Existing immutable outputs remain untouched. The caller must hold the run
lock; these routines are not a distributed lock or protection from arbitrary
concurrent changes to the filesystem. Cross-node filesystem behavior remains
to be tested on Alpine.

`sample_completion.verify(run, sample)` is read-only and independently
rehashes every required file. It checks marker, schema, identities, manifest
checksum, evidence links, required paths and effective HUMAnN log. It rejects
missing/corrupt files, linked outputs and linked directories under the run,
including a same-size content change. The logical @-free run alias may have
symlinked ancestors outside the run root. No path resolution is used to
construct a tool prefix. Relocating the entire run with its relative paths
preserved is supported. This verifies a certificate produced by the trusted
publication path; SHA256 is not a signature or proof against a party able to
rewrite both the marker and manifest. Reuse compatibility comparison with
current inputs and scientific identities remains 009B-3. Corrupt or unknown
certificates must not be treated as reusable or silently replaced. The schema
was bumped from 1 to 2 because the exact required inventory no longer includes
compressed SAM; schema-1 certificates are rejected rather than silently
rewritten or weakened. No actual schema-1 production certificates are expected
because the publication helper has not been integrated into execution.
The biological processing version remains 1.

## Retention and raw-read protection contract (009B-2-1)

**Original raw sequencing data are immutable.** No pipeline operation may
modify, rewrite, truncate, rename, move, delete, chmod, or otherwise alter raw
FASTQs or their source directories. This applies to both PE mates, SE reads,
and all aliases, during planning, profiling, recovery, result reuse and cleanup.
Do not treat missing raw input access during a later certificate verification
as permission to remove the original data. Reading on a filesystem that updates
access times may update atime; the pipeline must never explicitly change input
metadata. External writes by other processes are outside the pipeline's control.

Existing safeguards retained: `analysis_run.validate_paths` checks overlap of
writable run/reference locations with raw roots, including resolved aliases;
`analysis_run.ready` binds input roots read-only and disables automatic mounts
via `alpine-common.config`; the preprocessing CLI verifies read-only mounts
before running tools; `verify_pilot_mounts.py` checks raw paths and staged input
identities in the actual task. `sample_identity` opens input data read-only and
rehashes before certification. The new `protect_raw` check refuses certificate
publication when its run overlaps an original input directory or a resolved
input target directory, and rechecks before creating the certificate. These
checks are defense in depth, not an independently verified guarantee about all
filesystem aliases, concurrent external writers, or future cleanup code. Live
Alpine mount/alias behavior and full-depth integration must still be validated.

Default retention classes (not new user-selectable configuration yet):

- **Always retain:** original raw reads, clean paired/SE/orphan streams, required
  QC reports/accounting, both native MetaPhlAn profiles, marker mapping, replay
  evidence, native HUMAnN tables, certified provenance and logs, final cohort
  tables and reports. Reuse copies must never overwrite the original source.
- **Temporary:** both SAM variants, combined profiling FASTQ, HUMAnN alignments
  and sample-specific temporary nucleotide databases, nucleotide-unaligned
  reads, per-sample derived/regrouped intermediates, redundant work outputs.
- **Preserve for investigation:** failed/incomplete task work until controlled
  recovery or explicit review. A successful process exit is not alone grounds
  for deleting a file.

009B-2-1 adds no deletion or cleanup implementation. In 009C, separate
sample-level cleanup from run-level cleanup; delete only explicitly recognized
pipeline-owned scratch outputs after the certificate and downstream dependency
checks pass. Never recurse through symlinks or delete via arbitrary manifest
paths/globs, never target raw/clean roots, original input inodes, references,
containers, source results or their aliases; reject ambiguous ownership and
unexpected paths, preserve required evidence, log removals and bytes reclaimed.
Inspect actual work/cache paths and task dependencies, verify read-only mounts
and writable path isolation, and test PE/SE/mixed layouts, malicious/mistaken
paths, failures and interrupted cleanup before enabling deletion. Benchmark
peak temporary storage and final retained bytes. Until that integration passes,
existing intermediate files remain in place.

## Validation

Run from the verified @-free checkout after applying and committing this
patch over revised 009B-1-1:

```bash
python3 -m pytest alpine/tests/test_sample_completion.py -q
python3 -m pytest alpine/tests -q
```

The original 19 synthetic tests cover PE-only, SE-only, mixed and unfinished cohorts,
zero-read orphan streams, exact required paths, no overwrites, missing outputs,
output and raw drift before certification, same-size corruption, linked
outputs, incorrect staged read or taxonomic profile, failed task, effective
log mismatch, altered QC report, interrupted marker publication, invalid
schema, prospective plan rejection, snapshot drift, and relocation/cache-free
verification. Five additional tests cover SAM absence before certification, SAM removal
after certification, raw byte and inode/mtime/ctime/mode preservation, direct
raw/run overlap, and overlap through an input symlink. The cache-independent
test hides synthetic inputs rather than deleting them. The 24 tests passed
locally under pytest. Fixtures use the existing ACCESS-safe temporary-directory
helper. They simulate the output formats and task evidence, not actual tool
execution or real SIF/reference integrity. Existing handoff and taxonomy
validator tests passed after the small shared-helper refactors. No real data,
Nextflow, Slurm or Apptainer job was executed for this increment.

## Next

009B-3: explicit previous-run reuse planning using schema-2 verified certificates and
009B-1 compatibility; no automatic discovery or overwriting. Distinguish
missing, incomplete, corrupt and incompatible results. 009C: wire initial
identity collection, task completion, immutable output publication, resume,
reused/new sample aggregation, safe dependency-aware cleanup and live preflight checks into actual compute
execution; retain research-data gate until validated. No cohort run yet.
