# Staged validation plan (development, not production)

1. Inspect `alpine/upstream.commit` and upstream `main.nf`, `conf/params.config`,
   `conf/base.config`, `subworkflows/functional_profiling.nf`, and the MGX QC modules.
   Verify the exact process selectors and schema against that checkout. Do not
   upgrade upstream mid-study. Nextflow 25.10.2, Java 23.0.2 and Apptainer 1.4.5-3.el8 were verified on Alpine.
2. On a compute node, test Apptainer bind permissions and versions. Build or supply
   the profiling SIF. The candidate definition has not been solved/built here;
   save SIF SHA256 and explicit conda package list. Confirm the three HUMAnN
   databases are the agreed generation and mapping files are discoverable by
   HUMAnN 3 utilities. Verify the marker index and all expected index components.
3. Short nested Slurm test passed (child job 38228431, node c3cpu-e2-u7).
   Long-duration production controller and concurrency remain untested.
   See `alpine/docs/CONTAINER_BUILD.md` for the next stage.
4. First complete the 006C-1 launcher preflight (see `LAUNCHER_PREFLIGHT.md`)
   and the 006C-2 integration-only test (see `PILOT_INTEGRATION.md`). The old
   direct smoke submission remains disabled. For 006C-3, use public microbial
   toy reads, not actual research samples. First validate direct FASTQ MetaPhlAn
   inside the SIF; only then run the integrated profiling-only baseline. The baseline deliberately uses rel_ab,
   bypasses QC and disables regrouping. Upstream may still generate relab outputs;
   these are diagnostics, NOT the agreed final CPM tables. Confirm no samples drop.
5. Test direct MetaPhlAn invocation with the native 4.1.1 Bowtie2. If it fails,
   collect exact error, versions and `module list`; test separately with pinned
   Alpine Bowtie2 module and SAM input. Match native alignment flags, index, and
   query count (`--nreads` if supported/required). Compare profiles and estimated
   unclassified fraction; do not substitute arbitrary Bowtie2 parameters.
6. Add the production extensions in the pinned fork: fastp, paired and independent
   orphan KneadData streams, strict host filtering, separate PhiX vs host QC,
   dual MetaPhlAn profiles from one alignment, CPM with specials, functional
   regrouping, taxonomy merge, and per-sample QC. Wire helpers into Nextflow DAG.
   Test using synthetic controls with known human/PhiX and microbial fragments.
   Verify paired and orphan counts reconcile, no contaminant-generated orphan
   survives, no read is duplicated, and all clean reads reach both profilers.
7. Build the combined human/PhiX index from exact assembly accessions and FASTA
   URLs; retain provenance/checksums, prefix contigs and deduplicate exact sequences.
   A single combined index requires class-aware hit accounting (including
   ambiguous hits and additional mates discarded); alternatively sequential
   PhiX and human screening if validated and agreed. Do not infer separate rates
   from aggregate KneadData logs. Pin Bowtie2 index builder version.
8. On 5-10 full samples: compare same reads in different order for HUMAnN's
   nucleotide subject-coverage issue, record differences, and retain 50% unless
   evidence supports changing it. Benchmark with sacct and Nextflow trace.
   Validate all taxa, bacterial tables, special rows, stratification, sample order,
   normalization denominators, zero-denominator cases and QC flags. Verify
   resume/cache and database-change invalidation. No automatic QC exclusion.
9. Freeze release only after tests pass. Add production run mode and remove
   the explicit smoke gate only after end-to-end approval.

## Debug handoff
Return exact upstream/fork commit, sanitized site configuration, software versions,
Nextflow version, `nextflow.log` error excerpt, Slurm controller logs, failed task
`.command.sh` and `.command.err` (redact paths/IDs as needed), and `sacct` summary.
Never upload raw human reads, SAMs containing human reads, or protected metadata.
