# 009C-3: Certified cohort aggregation

009C-2 passed the Alpine regression suite and all three public-data execution routes (new processing, complete reuse, mixed reuse), as reported by the user. This increment adds full cohort aggregation to the same controlled `--analysis --execution-test` route. Production `--analysis` remains gated. Use only public/synthetic non-sensitive reads.

## Contract

The immutable `samplesheet.csv` defines the exact cohort and column order. Every sample must have a schema-2 certificate compatible with the execution plan and a verified permanent-file inventory. The controller retains `sample-execution-status.json` unchanged as a sample-certification checkpoint (including `cohort_aggregation: not_run`); it is not the final cohort status. All-new, all-reused and mixed cohorts use the same aggregation route. The legacy pilot size restriction is not applied to the certified cohort route. No historical task cache or historical source directory is required to build the tables once samples have been imported.

The controller holds its existing lock and validates run identity, configuration, database readiness, current raw metadata, sample certificates and all required file hashes. Taxonomy merging runs on the controller. QC and functional aggregation use separate Nextflow phases (`cohort-qc`, `cohort-functional`) with the pinned QC/profiling images and the existing PREPROCESS_REPORT/FUNCTIONAL_TABLES allocations. No new scientific parameters, containers, reference versions or biological processing version changes. The existing scientific aggregation methods are reused. Native and CPM abundance matrices include protected special features according to the existing methods; pathway coverage remains native. Known HUMAnN 3.9 subject-coverage order dependence remains recorded as a preliminary-result limitation.

QC uses certified read-accounting files and explicitly selected certified fastp and FastQC reports, including raw and nonempty clean streams. It validates MultiQC source ledger and exported module data coverage, rejecting dropped or duplicate reports. MultiQC display names are not assumed to equal cohort sample IDs. Taxonomy includes both native research metrics (all taxa, bacterial rank tables and renormalized bacterial relative abundance) and the HUMAnN-compatible native relative abundance matrix. Functional aggregation consumes certified native HUMAnN tables and preserved commands/settings; KO/EC mappings must match the sealed utility component receipt. MetaCyc reaction regrouping uses the existing bundled mapping. No extra copy of each sample's native or normalized tables is published by this route; merged native/CPM tables are permanent. Original native per-sample tables remain in their certified paths.

## Publication

Staging is `cohort-staging/` in the current run. Nothing is overwritten or deleted. Required sample order, QC accounting, report coverage, feature rows, numeric values, native output provenance, mapping hashes, effective settings and output inventories are checked. Completed aggregation-task trace/commands are recorded and published task outputs are checked against actual task files. The controller then writes the manifest and checksum-bound marker and promotes the staging directory to `results/cohort/` on the same filesystem. Failure leaves staging and existing sample certificates intact; interrupted-run recovery and safe cleanup remain 009C-4 work.

Final paths relative to the run:

- `results/cohort/summary/read_accounting.tsv`, `multiqc_report.html`, `multiqc_data/`, `validation.json`
- `results/cohort/taxonomy_metaphlan_4.1.1/all_taxa/`, `bacteria_only/`, `humann_compatible_relative_abundance.tsv`, `taxids.tsv`, `validation.json`
- `results/cohort/functional_humann_3.9/merged/`, `logs/`, `validation.json`, `KNOWN_LIMITATIONS.txt`
- `results/cohort/aggregation-plan.json`, `cohort-manifest.json`, `COHORT_COMPLETE`

The final manifest records `status: complete`, `cohort_aggregation: passed`, exact sample order, reuse/processing inventories, source certificate hashes, run identity and sample summary hashes, task evidence and full output file checksums. Final controller marker: `ANALYSIS_EXECUTION_TEST_COHORT_PASSED`. Sample-only success is not cohort success. Run integrity can later be checked with `python3 -s alpine/bin/cohort_aggregation.py verify --run "$run"` in a compute allocation (full permanent output and certificate byte reads, shared run lock). No cache dependency for final verification. Do not edit old runs to insert a cohort completion marker.

## Alpine validation

Apply the patch after 009C-2, commit/push/pull, and run:

```bash
python3 -m pytest alpine/tests/test_cohort_aggregation.py -q
python3 -m pytest alpine/tests -q
```

Use the original mixed public fixture (`demo`, `zymo_A`, `zymo_B`) in a new managed run. Use the external resource JSON if customized. With the three successful 009C-2 runs present and unchanged, automatic discovery should reuse all three samples and run only live preflights, mount probe and cohort aggregation, not biological tasks. Preserve the old runs and staging for C4 validation. An unexpected pending sample or conflict should be diagnosed from the execution plan/logs, not resolved by deleting earlier results. Ordinary production execution and automatic cleanup are not enabled. Real Nextflow, Slurm, Apptainer, MultiQC and HUMAnN aggregation CLI execution must be confirmed on Alpine; local tests are synthetic/mocked at those boundaries.
