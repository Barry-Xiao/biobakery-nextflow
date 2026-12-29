# 008B: integrated public-data pilot

Prerequisites: validated 008A-1 QC image (`PREPROCESS_SIF` in site.env),
validated profiling image, and sealed reference release v1. No rebuild required.
Retain all old settings and both images. This is still an explicit **maximum
three public/synthetic sample pilot**, not production or resume support.

```bash
project=/scratch/alpine/.xsede.org/sxiao3/SmartUnderwear_microbiome
repo="$project/biobakery-nextflow"
fixture="$project/test_data/006C-3d.2LZgA6xj"
bash "$repo/alpine/run.sh" --input "$fixture/sheets/mixed.csv" \
    --integrated-pilot --reads-root "$fixture/reads" \
    --outdir "$project/test_runs" --run-name integrated_pilot
```

One controller runs the existing reference route, mount probe, preprocessing,
analysis and functional-table workflows in order. QC and profiling parameters
are snapshotted; both container identities are checked. No upstream modules
or software/reference locks are changed. Preprocessing resources remain 8 CPUs,
48 GB, 2 h; toy profiling allocations remain 8/32 GB/2 h for MetaPhlAn and
16/32 GB/2 h for HUMAnN. Full-depth resource estimates are not implied.

The QC task creates one private single-stream profiling FASTQ for its sample,
without an additional Slurm job, from R1, R2, orphan1, orphan2 in that order
(or only R1 for SE). It preserves every sequence and quality string exactly,
with no further filtering, merging of overlapping mates or subsampling.
Temporary query IDs are `bb_<stream>_<1-based ordinal>` to avoid mate QNAME
collisions; the original headers remain in the original clean streams and
are recoverable by stream and ordinal. FASTQ plus lines are standardized to
`+`. Changing query identifiers can affect alignment tie-breaking; do not
expect bitwise equality to a run with original names. This does not fix the
known HUMAnN nucleotide coverage-order bug.

Original sample sheet and permanent clean files remain unchanged. A derived
`profiling-samplesheet.csv` uses each combined file as a single input; this is
not a declaration that the original library was single-end. Combined files
and manifests are under `profiling-inputs/` (run-private staging, not under
results). Keep them through pilot review; eventual scratch cleanup policy is
pending. A zero-clean-read sample fails closed; ordinary QC warnings do not
exclude a sample. Hashes and actual stream read/base counts are recorded.

After both native MetaPhlAn profiles are validated, the functional-table task
verifies the actual completed MetaPhlAn and HUMAnN task commands and staged
input identity, handoff and published clean hashes, and the MetaPhlAn processed
read count. This verifies HUMAnN's input identity, not a separate HUMAnN
processed-read counter. The combined input must resolve to the same file in
both tasks (default symlink staging); do not weaken that check if Alpine
staging behaves differently, inspect the actual commands/paths first.

Expected final marker: `INTEGRATED_PILOT_COMPLETED (QC, taxonomy, functional
 tables; preliminary)` (on one line), controller exit 0. Check
`results/functional_humann_3.9/profile_handoff.json`, `validation.json` in
preprocessing/taxonomy/functional outputs, and phase traces. Expected clean
read counts for the prior toy fixture: demo 20599, zymo_A 37164, zymo_B 37104
(if preprocessing matches 008A); reconcile against the new run's accounting.
HUMAnN-derived functional results remain preliminary. Do not launch the
86-sample cohort yet. No new software installation or site.env change.
