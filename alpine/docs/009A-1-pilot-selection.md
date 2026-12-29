# 009A-1: reusable benchmark sample selection

This is a selection-only update on top of 008B. No execution, container,
reference, scientific or resource settings change. The existing integrated
pilot remains limited to three public/synthetic samples. Do not launch the
selected full-depth samples until the full-depth analysis interface is ready.

From the repository, using an existing native four-column MGX sheet:

```bash
python3 alpine/bin/select_pilot_samples.py \
  --input /path/to/samplesheet.csv \
  --reads-root /path/to/raw_fastqs \
  --output /path/to/pilot.csv \
  --n-samples 5 --strategy depth
```

`--reads-root` must contain all source FASTQs and be a dedicated raw-data
folder. Both outputs must be outside it (including symlink aliases). The
output parent must already exist. The selector does not decompress reads,
modify raw files, or verify FASTQ contents. All original paths and sample
sheet order are preserved. It checks readable nonempty regular input files,
unique sample names and unique file identities. Existing output files are
never overwritten. A report can remain if publication of the CSV fails;
inspect it and use fresh output paths rather than overwrite automatically.

Default ranking uses total compressed input bytes per sample (R1 plus R2 for
PE). This is a proxy, not a read count or an estimate of clean microbial
depth. If actual raw read counts or bases are available, provide a CSV with
exactly `sample,raw_reads` or `sample,raw_bases` and a positive integer for
every sample, using `--depth-csv /path/to/depth.csv --metric raw_reads` or
`--metric raw_bases`. Count individual reads, not pairs. The selector does
not independently verify supplied counts.

Default depth strategy for five samples targets P10, P50, P75, P90 and the
maximum; other sample counts span P10 to the maximum at evenly spaced
percentile targets. Ranks are rounded to the nearest integer (Python ties to
even), constrained to unique ascending ranks with room for all remaining
selections. Ties in the depth measure are ordered by sample ID. For one
sample choose the maximum. Other strategies: `largest`, `smallest`,
`random` (seed 42 by default, change with `--seed`). The ranking is for
computational benchmarking, not representative biological sampling.

Outputs are `pilot.csv` and `pilot.selection.json`. The JSON includes the
original sheet SHA256, complete depth ranking, metric, strategy, seed,
selected IDs and selection reasons. It is not a sample-result completion
manifest and does not authorize skipping analysis. Keep the original full
sample sheet and the selection report.

Next: enable a single full-depth analysis path for pilot and cohort, separate
scientific and resource configuration, design validated per-sample result
manifests before benchmarking, remove cross-phase configuration warnings,
and implement safe reuse/recovery. Benchmarking results may be reused only
after verifying compatible inputs, science, containers, reference and
outputs. Native Nextflow resume alone does not guarantee reuse after changes
to task commands or work/session paths. No sample should be skipped solely
because a same-named output directory exists.
