# 009C-4-2: Reviewed, explicit deletion of temporary data

**009C-4-3 update:** This page documents the historical manual interface, which remains available for eligible stopped runs. New execution-test controllers invoke automatic cleanup after cohort publication; see [009C-4-3](009C-4-3-automatic-cleanup.md). Do not manually clean a new run already carrying cleanup receipts.

009C-4-1 live audit and full pytest regression passed by user report. This increment adds a **standalone deletion-enabled helper**, not automatic controller invocation. Production remains gated. First verify the real deletion behavior on the already certified C3 run and a new completed public-data run containing newly processed biology. Do not use older sample-only C2 runs as cleanup targets. No automatic recovery of partially deleted work or in-place Nextflow resume is introduced.

## Safety and ownership contract

Use the absolute @-free path of a managed execution-test run directly under recorded `RUN_ROOT` or `RUN_ROOT/analysis`. Confirm the controller and all its child jobs have stopped, and do not modify any files or run jobs in that directory between plan and apply. The controller lock is cooperative; it cannot stop unrelated processes, external path changes or abandoned scheduler tasks. Do not put personal data in task work directories. The helper does not query Slurm or prove that external writers are absent.

`run_cleanup.py --run RUN` is read-only. It verifies historical snapshots, raw-root exclusions (including imported historical roots), controller exit 0, all permanent sample and cohort checksums, and the exact cohort certificate. No incomplete, failed, sample-only, unsafe, linked or unverified-trace group is eligible. The entire operation stops if any inspected group has blocked entries or hardlinks, or if a task cannot be matched unambiguously. The plan is bound to the run inode, snapshot and final manifest checksums, relevant mount inventory, exact metadata inventory of each selected tree, and task evidence. It reports a SHA256, paths, logical and allocated-byte estimates, and untraced entries that will be retained. It does not authorize deletion by itself.

Only task directories selected by completed trace rows, with unique matching hash prefix, regular `.command.sh` and `.exitcode` equal to 0, are eligible. Primary biological and cohort tasks must agree with their preserved certificate evidence where the corresponding work phase still exists. Untraced work entries, work roots and hash buckets are left in place. `profiling-inputs` is eligible only if it matches the processed-sample inventory and certified handoff bytes and metadata. `pending-profiling-results` is eligible only if each regular publication has a matching filename, size and byte hash in a trace-backed analysis task, with the three exact retained workflow-report exceptions documented below; unknown content, empty unexpected directories and links block cleanup. These checks are deliberately conservative and may block a legitimate Nextflow publication layout; inspect real evidence rather than relax the rules blindly. The stage check rereads large files, so use compute resources. All other areas (including runtime caches, acquisition, construction, permanent results, previous runs and reference directories) are excluded. `cohort-staging` always blocks cleanup if present.

Apply requires the exact reviewed plan SHA256 and `--jobs-stopped`. It takes an exclusive run lock, rebuilds the plan and compares the digest before any write or deletion. It creates `cleanup-started.json` exclusively and durably, containing the plan and archived task commands/trace rows. Deletion uses descriptor-relative `O_NOFOLLOW` directory traversal, checks device, ownership, mounts, inode/metadata and expected entries, and unlinks only the selected regular files or symbolic links themselves; never follows a staged link or deletes its target. It does not use recursive shell deletion or `nextflow clean`. Hardlinks, special entries, new mounts and changed files fail closed. Pending publications are removed before their task sources. No unrelated work or failure evidence is deleted. After deletion, all certified outputs and immutable run snapshot are verified again and a write-once `cleanup-complete.json` is published. `removed_allocated_bytes_estimate` is not actual quota recovery. If an interruption leaves the started receipt without a complete receipt, preserve remaining files and receipts and diagnose manually; no retry or rollback is implemented. Cleanup cannot be reversed, and the removed task cache cannot be used for in-place resume. Successful sample/certificate reuse does not require that cache.

Raw input FASTQs and their directories are never cleanup targets. Raw inputs, source runs, reference data, containers and the repository are outside the selected roots. Protection depends on the managed run contract and no external writers or changes to mounts; this is not a sandbox against malicious modification by the same user or administrator. Read-only checks may update filesystem-managed access timestamps.

## Validation on Alpine

```bash
python3 -m pytest alpine/tests/test_run_cleanup.py alpine/tests/test_run_retention.py -q
python3 -m pytest alpine/tests -q
```

Use the known successful C3 run (3 reused samples, 91 certified cohort files). On a compute node, create the plan outside the run:

```bash
project=/scratch/alpine/.xsede.org/sxiao3/SmartUnderwear_microbiome
repo="$project/biobakery-nextflow"
run="$project/runs/analysis/009C3_cohort_20261229T214939Z_0v23p6cb"
plan=$(mktemp "$project/test_data/009C42-plan.XXXXXXXX")
python3 -B -s "$repo/alpine/bin/run_cleanup.py" --run "$run" > "$plan"
cat "$plan"
```

Review every root and retained untraced entry. Expected roots belong only to `mount-probe/work`, `cohort-qc/work`, and `cohort-functional/work`. Do not apply if an audit or plan fails or if ownership is unclear. Once all old jobs are confirmed stopped and the plan is reviewed, the explicit deletion test is:

```bash
digest=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["plan_sha256"])' "$plan")
python3 -B -s "$repo/alpine/bin/run_cleanup.py" --run "$run" \
    --apply --expect-plan-sha256 "$digest" --jobs-stopped
python3 -B -s "$repo/alpine/bin/cohort_aggregation.py" verify --run "$run"
```

Expect `status: cleanup_complete`, preserved sample inventory and cohort digest, and `COHORT_INTEGRITY_PASSED`. The audit's previous 20.65 MiB allocation estimate includes the entire candidate groups; the narrower trace-backed plan may select fewer bytes. Preserve the cleanup receipts. Do not run this on a sample-only C2 run, and do not remove old raw reads or older pilot runs. Run a fresh all-reused execution-test (explicitly `--reuse-from` cleaned C3 run) to validate reuse independent of removed task directories. Then run a new complete controlled biological cohort with a distinct test sample ID (to avoid competing certificates for existing test IDs), inspect its cleanup plan, and test pending profiling and work removal. Actual interrupted biological run recovery and automatic controller wiring remain subsequent work. No production gate release yet.


## 009C-4-2-1: retain workflow-level reports (2026-12-29)

Live mixed PE/SE execution succeeded, including reuse from the cleaned C3 run, and the three original public FASTQ checksums matched. Cleanup planning stopped on `pending-profiling-results/input_check/mgx_failed_samples.txt`. The actual unmatched inventory contained exactly three files generated at workflow level, rather than via task publishDir: `input_check/mgx_failed_samples.txt` (0 bytes), `input_check/mgx_input_check.tsv` (112 bytes, PASS for the pending sample, 37104 reads), `pipeline_info/software_versions.tsv` (77 bytes, HUMAnN 3.9 and MetaPhlAn 4.1.1). The fourth provenance file, `pipeline_info/pipeline_log.txt` (3615 bytes), has a task-file match. Upstream `subworkflows/check_inputs.nf` and `modules/utils/version_log/main.nf` establish their origin.

The three exact workflow paths are exempted from task-output matching **only because they are retained**, not eligible for deletion. All other publications still require filename, size and SHA256 agreement with a successful task output, including `pipeline_log.txt`. An unknown report even within the two known directories, a nonempty failed-sample list, linked/hardlinked entries, mounts and unexpected empty directories still stop cleanup. Reports are retained in place under `pending-profiling-results/input_check` and `pending-profiling-results/pipeline_info`; no move, copy, or rewrite is necessary. If retained reports exist, the planner selects other verified immediate subdirectories of the publication root separately; matched direct regular-file publications, if any, are conservatively retained too. No whole-parent deletion in this case. Retained file sizes and SHA256 hashes are bound to the plan in `retained_publications`, reverified after deletion, and recorded in the completion receipt. The audit may count retained reports among review-candidate bytes; only the deletion plan defines actual selected roots. No certificate or processing-version change. All-reused runs without staged reports keep the existing behavior. Previous cleanup receipts are not rewritten or retried.

After applying the corrective patch, run `python3 -m pytest alpine/tests/test_run_cleanup.py alpine/tests/test_run_retention.py -q`, then the full suite. Replan the already completed mixed biological test (no rerun). Inspect the selected roots and the `retained_publications` map; no selected root may be the whole `pending-profiling-results` tree or either report directory. Continue with exact reviewed digest and stopped-job confirmation only after reviewing the new plan. Production remains gated; automatic cleanup and recovery integration are unchanged.
