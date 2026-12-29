# 009C-4-1: Read-only recovery and temporary-storage audit

009C-3 live Alpine all-reused cohort aggregation passed (three samples, 91 certified cohort files), and the user confirmed the full pytest suite passed. This increment deliberately introduces **no deletion**. First validate the inventory on the actual Alpine filesystem, including staged Nextflow links, before designing a deletion transaction. The existing controller, launcher and production gate are unchanged. No raw reads are modified, moved, copied or deleted.

## Audit contract

Run the standalone helper on a compute node, for one existing managed `analysis_test` run. It opens the existing controller lock read-only and takes a nonblocking shared lock; an active exclusive controller is rejected. It verifies historical immutable snapshot hashes without requiring the historical Git checkout, parses (never sources) the saved settings and protects recorded current/historical raw roots, repository, reference and image locations. Existing sample certificates are verified with full byte hashes; when a final cohort certificate exists, the cohort and all sample files are verified through the existing independent verifier. Historical source runs and original raw reads need not be accessible for this audit. This is not a live input-compatibility check or a fresh biological analysis.

States:

- `cohort_verified`: final cohort and sample certificates verify, controller exit is 0. Known temporary areas may be listed as `review_candidate_only`.
- `cohort_verified_exit_unconfirmed`: final cohort verifies but controller success is not confirmed. Retain all.
- `samples_certified_only`: every sample certificate verifies, but no final cohort completion marker. Includes intentional 009C-2 sample-only runs. Retain all.
- `incomplete`: missing or unfinished sample certificate(s). Retain all. A present marker with invalid content or missing/corrupted required files causes an error, never ordinary incompleteness. A changed snapshot, unsafe path or linked certificate also causes an error.

The report includes the certified/uncertified sample inventory, certified sample/cohort logical bytes and separate temporary-area sizes. Only fixed run-local locations are inspected: `profiling-inputs`, `pending-profiling-results`, `cohort-staging` (always retained), and `work` under mount-probe, preprocessing, analysis, cohort-qc, cohort-functional. Phase reports/logs outside work, permanent results, certificates, reference acquisition/construction, runtime caches, unknown top-level directories and previous runs are excluded. Work requires an all-completed exit-0 trace to be a review candidate. No claim is made that every file within a candidate directory is owned or disposable; future deletion must prove that separately. The audit counts independent regular-file logical and allocated bytes (`st_blocks * 512`), not a quota or guaranteed reclaimable storage. Symlinks are counted but never followed; hardlinked bytes are excluded and their group is retained. Nested mounts (including same-device Linux bind mounts reported in mountinfo), device changes and special files are blocked; directory traversal below the run is descriptor-relative with no-follow flags. A linked group root causes an error. Review candidate sizes are estimates only, and storage outside the listed groups is not measured.

No write, delete, rename, lock creation, scheduler action or automatic resume is performed. `deletion_authorized` is always false. The lock is cooperative, not proof that abandoned Slurm child tasks have exited; this audit does not query the scheduler. The filesystem can change outside pipeline control. Keep all results and work evidence during this increment. Use `-B -s` to avoid writing Python bytecode or loading user site packages.

## Recovery approach

For a failed/interrupted run, retain the existing directory unchanged. Once the old controller and its child jobs are confirmed stopped, launch a **new** managed execution-test with the original sample sheet, same reads root, and chosen current resource configuration. The existing reuse mechanism independently hashes current inputs and checks scientific compatibility and output integrity before importing a certified sample. Missing or incomplete samples are eligible for processing anew; completed but corrupt/conflicting results stop with an error. If an aggregation-only failure occurred after all samples were certified, a new all-reused run can regenerate cohort outputs without biology. Use automatic discovery normally, or `--reuse-from OLD_RUN` for explicit source selection if appropriate. Never delete old certificates to resolve a conflict. No in-place resume or partial-task cache recovery is introduced. Actual automatic cleanup, cleanup transaction safety, storage accounting after deletion and live interruption validation remain subsequent C4 work.

## Alpine validation

```bash
python3 -m pytest alpine/tests/test_run_retention.py -q
python3 -m pytest alpine/tests -q
```

Then audit the successful C3 run and an earlier C2 mixed run using their actual absolute @-free paths, on a compute allocation. No additional profiling run is required:

```bash
python3 -B -s "$repo/alpine/bin/run_retention.py" --run "$run"
```

For C3 expect `cohort_verified`, three certified samples, exit 0 and `deletion_authorized: false`. For C2 mixed expect `samples_certified_only`, two certified samples, no review candidates, and `deletion_authorized: false`. If the audit fails, provide its exact diagnostic and preserve all files. Review the group sizes, traces and link counts before enabling any deletion. Real Alpine filesystem and scheduler behavior not validated by local synthetic tests.
