# 010A: enable full-depth analysis after 009C acceptance

009C-4-3 passed the live Alpine controlled mixed-reuse/automatic-cleanup test
and full pytest regression by user confirmation. `--analysis` without
`--plan-only` or `--execution-test` now creates an immutable `analysis` run.
The same controller path as `analysis_test` executes it. Development pilots
and `--execution-test` remain public/synthetic only; plan-only remains
nonexecuting. Both executable analysis modes support the existing reuse,
certification, final aggregation, retention and automatic cleanup contracts.
No biological processing version bump, science/profile byte changes, image,
reference, resources default, retention rule or upstream code changes.
Historical `analysis_test` snapshots remain recognized; compatibility still
uses validated input and processing identities, not source mode or Git SHA.
Recovery is a fresh run, not in-place resume. Do not alter older runs.

## 010B: already selected

Use the exact existing five-sample CSV and matching `.selection.json` from
`select_pilot_samples.py`; do not reselect, rename IDs, subsample reads or
copy raw FASTQs. Compare selected count/order, original sheet SHA256 and
input-size inventory before execution. The depth metric in the report is
what was actually used, not necessarily raw read count. Do not paste research
sample IDs or private raw paths into public logs or external services.

## 010C: first full-depth benchmark

On Alpine, verify clean tracked Git checkout, successful full pytest, actual
external benchmark resource JSON (or tracked template if unmodified), user
scratch quota (`curc-quota`, from login/compile node if needed), existing
jobs and institutional approval for these human-derived reads on the chosen
filesystem. A filesystem-wide `df` is not a user quota. Full-depth temporary
storage demand and memory/time sufficiency have not been established. Do not
extrapolate quota requirements from tiny public fixtures. Reserve adequate
headroom and stop for review if uncertain. The plan writes only a new plan
artifact outside the raw tree; it submits no jobs or prepares references.

```
bash "$repo/alpine/run.sh" --input "$sheet" --analysis --plan-only \
    --reads-root "$reads" --resources "$resources" --run-name 010C_plan
```

Require both ANALYSIS_PLAN_CONFIGS_PASSED and ANALYSIS_PLAN_ONLY_COMPLETED for
the already sealed release. Review the effective configuration and actual
resources. Do not launch if references are not ready. After approval of
these checks, submit one new benchmark run through the same launcher:

```
bash "$repo/alpine/run.sh" --input "$sheet" --analysis \
    --reads-root "$reads" --resources "$resources" --run-name 010C_benchmark
```

No `--execution-test` for research data. Automatic compatible reuse is the
default, preserving benchmark sample eligibility for the full cohort and
avoiding conflicting duplicate certificates on recovery. For the first
benchmark expect five processed samples (if any reused, report that fact and
do not treat reused samples as new timing observations). Do not force rerun
of a compatible certificate solely to get timing. Keep the run directory,
controller job ID, and selection report. Do not edit tracked code while the
run is active. Do not manually invoke cleanup. Expect real controller exit 0,
ANALYSIS_SAMPLES_PASSED, ANALYSIS_COHORT_PASSED, ANALYSIS_CLEANUP_PASSED,
COHORT_INTEGRITY_PASSED from independent verification, all five sample
certificates and the complete cleanup receipt with raw_input_verification
passed. Retain original raw FASTQs immutably and all certified permanent
results. Failed/partial runs must be preserved; diagnose before recovery.

Collect phase trace TSVs and reports under preprocessing, analysis,
cohort-qc and cohort-functional; trace includes native Slurm IDs, CPUs,
%CPU, peak RSS, requested memory, walltime, submit/start/complete and I/O
counters. These are measured values, not the same as allocated resources;
compare with Slurm accounting using actual job IDs. Collect controller
runtime and per-sample read accounting and biological validation results.
Measure run-local allocated disk usage at coarse intervals while running if
possible (du without following symlinks); final retained usage plus cleanup
receipt estimate is not an exact peak. Do not traverse raw directories for
monitoring, alter the run during cleanup, or extrapolate a precise 86-sample
peak from these five samples. HUMAnN 3.9 KO/EC outcomes remain preliminary;
known nucleotide subject coverage order dependence is not fixed here.

This update does not approve the full 86-sample run before benchmark review.
