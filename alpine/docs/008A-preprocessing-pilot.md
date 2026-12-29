# 008A: preprocessing candidate and isolated Alpine pilot

The established 007B profiling SIF, sealed v1 reference release, and scientific
profiling parameters are unchanged. This update adds a separate QC image and
an explicit preprocessing-only pilot (maximum three public or synthetic samples).
It does not enable patient-data production or raw-to-profiling handoff yet.

## Scientific settings

`conf/preprocessing-pilot.json` is copied into the run identity and validated
against the currently supported settings. Fastp 0.24.0: automatic adapters
(including PE detection), cut_right 4/Q20, min length 75, disable polyG;
polyX, low-complexity filtering, correction, merging, dedup and subsampling are
not enabled. The additional default quality filtering is explicitly retained for
this pilot (Q15, <=40% unqualified bases, <=5 Ns, no mean-quality filter). Review
these before production. Phred33, four-line FASTQ, A/C/G/T/N, paired input
order and gzip integrity are checked; no mutation of inputs.

Host/PhiX: existing combined v1 large Bowtie2 index, independent single-end
alignments for every post-fastp read, --very-sensitive-local, --seed 0,
--reorder, one index load per sample. Stream SAM through memory; verify one
primary alignment per input and matching name/sequence. Discard both mates if
either maps, and screen quality orphans individually. Report directly mapped
GRCh38, CHM13 and PhiX (primary-hit assignment) separately from collateral
unmapped partner loss. A human/PhiX mixed pair is its own disjoint removal
category. No claim that primary labels represent exhaustive multi-hit origin.

TRF 4.09.1 with KneadData's 2 7 7 80 10 50 500 -h -ngs settings, run after host
screening. Remove both members of a pair if either has a detected repeat;
retain only preexisting quality-trimming orphans, not new host or repeat
orphans. Use bounded parallel read chunks; no complete TRF FASTA/data files.
FastQC on original and final nonempty streams. MultiQC reads only report
directories, not FASTQs. Read accounting uses actual FASTQ record counts;
fastp's PE summary may omit quality orphans. Flags are not exclusion rules.
Direct human percentage uses raw individual reads as denominator but only
post-fastp hits as numerator, so is not an estimate of pre-QC host fraction.
Raw QC summaries can contain short sequence snippets; protect all run outputs.
Task-private pre-depletion temporary files are removed on normal completion or
Python exception; hard termination may leave private scratch. No contaminated
FASTQ or SAM is a published output. No system temp assumptions: use verified
run alias and container bind checks. Empty clean streams are valid gzip files;
no-clean-read samples are flagged and the later profiling handoff must gate them.

## Candidate image and validation order

Build `containers/preprocessing.def` using `bin/build_preprocessing.sh` with
explicit, new @-free image and build paths outside the reads/reference trees.
Pinned top-level versions: fastp 0.24.0, Bowtie2 2.5.5, TRF 4.09.1,
FastQC 0.12.1, MultiQC 1.27.1, Python 3.12. The first solve is not yet a fully
pinned dependency lock: archive the actual explicit Conda export, package
versions, image/aligner hashes and recipe. A new SIF is published only after
normal Apptainer build tests and a separate actual-tool test of deterministic
synthetic PE and SE positive/negative controls, including real FastQC/MultiQC.
Do not bypass the tests. If build or test fails, examine actual logs rather
than editing versions or loosening controls. Set PREPROCESS_SIF in site.env
only after PREPROCESSING_IMAGE_READY.

Run `python -m pytest alpine/tests -q`, then use `alpine/run.sh --input ...
--preprocessing-pilot --reads-root ... --outdir ... --run-name preprocessing_pilot`
with the existing public mixed demo fixture. The launcher uses the existing
reference manager, checks both image fingerprints, verifies read-only mounts,
and runs three per-sample tasks plus a report task. Initial resources 8 CPU,
48 GB, 2 h per sample; report 2 CPU, 4 GB, 30 min; pilot only and unbenchmarked.
Nextflow must report PREPROCESSING_PILOT_COMPLETED and controller.exit 0.
See `results/preprocessing/summary/{read_accounting.tsv,validation.json,multiqc_report.html}`,
per-sample `clean`/`reports`/`read_accounting.json` and preprocessing trace.
Review actual read counts, CPU/RAM/time, TRF parsing, reference hits, FastQC
and MultiQC; do not infer full-depth behavior from toys.

## Subsequent integration (008B)

After actual tests pass, use all nonempty clean streams in a derived profiling
input (preserve original PE/orphan files, no duplicated permanent FASTQs),
validate profiling read counts equal preprocessing counts, combine QC and
profiling warnings, and keep original/derived manifests and provenance.
Then full-depth benchmark (009) and preliminary 86-sample cohort (010).
Keep marker mappings and clean FASTQs for later depth-standardized diversity
analyses. No rarefaction or custom sulfur reference, HUMAnN patch, downgrade,
software-lock or database change in this update.
