# 009C-4-2: Reviewed, explicit deletion of temporary data

009C-4-1 live audit and full pytest regression passed by user report. This increment adds a **standalone deletion-enabled helper**, not automatic controller invocation. Production remains gated. First verify the real deletion behavior on the already certified C3 run and a new completed public-data run containing newly processed biology. Do not use older sample-only C2 runs as cleanup targets. No automatic recovery of partially deleted work or in-place Nextflow resume is introduced.

## Safety and ownership contract

Use the absolute @-free path of a managed execution-test run directly under recorded `RUN_ROOT` or `RUN_ROOT/analysis`. Confirm the controller and all its child jobs have stopped, and do not modify any files or run jobs in that directory between plan and apply. The controller lock is cooperative; it cannot stop unrelated processes, external path changes or abandoned scheduler tasks. Do not put personal data in task work directories. The helper does not query Slurm or prove that external writers are absent.

`run_cleanup.py --run RUN` is read-only. It verifies historical snapshots, raw-root exclusions (including imported historical roots), controller exit 0, all permanent sample and cohort checksums, and the exact cohort certificate. No incomplete, failed, sample-only, unsafe, linked or unverified-trace group is eligible. The entire operation stops if any inspected group has blocked entries or hardlinks, or if a task cannot be matched unambiguously. The plan is bound to the run inode, snapshot and final manifest checksums, relevant mount inventory, exact metadata inventory of each selected tree, and task evidence. It reports a SHA256, paths, logical and allocated-byte estimates, and untraced entries that will be retained. It does not authorize deletion by itself.

Only task directories selected by completed trace rows, with unique matching hash prefix, regular `.command.sh` and `.exitcode` equal to 0, are eligible. Primary biological and cohort tasks must agree with their preserved certificate evidence where the corresponding work phase still exists. Untraced work entries, work roots and hash buckets are left in place. `profiling-inputs` is eligible only if it matches the processed-sample inventory and certified handoff bytes and metadata. `pending-profiling-results` is eligible only if each regular publication has a matching filename, size and byte hash in a trace-backed analysis task; unknown content, empty unexpected directories and links block cleanup. These checks are deliberately conservative and may block a legitimate Nextflow publication layout; inspect real evidence rather than relax the rules blindly. The stage check rereads large files, so use compute resources. All other areas (including runtime caches, acquisition, construction, permanent results, previous runs and reference directories) are excluded. `cohort-staging` always blocks cleanup if present.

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
