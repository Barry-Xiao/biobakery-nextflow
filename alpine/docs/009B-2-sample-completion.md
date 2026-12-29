# 009B-2: native sample completion and integrity

Baseline: 009B-1 plus **revised** 009B-1-1 resource patch. No scientific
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
  The existing compressed SAM in `results/metaphlan/bzip/` is included in the
  required inventory; the duplicate uncompressed SAM is not required for
  completion. This does not change either upstream publication or retention.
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
to delete any data now; raw/clean data retention and safe scratch cleanup
remain unchanged. The manifest inventory is a required reuse subset, not an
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

`result-manifest.json` schema 1 embeds input and biological processing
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
certificates must not be treated as reusable or silently replaced.

## Validation

Run from the verified @-free checkout after applying and committing this
patch over revised 009B-1-1:

```bash
python3 -m pytest alpine/tests/test_sample_completion.py -q
python3 -m pytest alpine/tests -q
```

19 new synthetic tests cover PE-only, SE-only, mixed and unfinished cohorts,
zero-read orphan streams, exact required paths, no overwrites, missing outputs,
output and raw drift before certification, same-size corruption, linked
outputs, incorrect staged read or taxonomic profile, failed task, effective
log mismatch, altered QC report, interrupted marker publication, invalid
schema, prospective plan rejection, snapshot drift, and relocation/cache-free
verification. Fixtures use the existing ACCESS-safe temporary-directory
helper. They simulate the output formats and task evidence, not actual tool
execution or real SIF/reference integrity. Existing handoff and taxonomy
validator tests passed after the small shared-helper refactors. No real data,
Nextflow, Slurm or Apptainer job was executed for this increment.

## Next

009B-3: explicit previous-run reuse planning using verified certificates and
009B-1 compatibility; no automatic discovery or overwriting. Distinguish
missing, incomplete, corrupt and incompatible results. 009C: wire initial
identity collection, task completion, immutable output publication, resume,
reused/new sample aggregation and live preflight checks into actual compute
execution; retain research-data gate until validated. No cohort run yet.
