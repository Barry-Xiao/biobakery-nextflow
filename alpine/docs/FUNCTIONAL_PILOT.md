# 007A: functional profiling methodology pilot

This is an incremental development step, not a production release. Use the
public HUMAnN demo or the previously validated mixed SE/PE toy sheet (up to
three samples). Do not use the 86 research samples or raw human reads yet.

Run from the verified absolute @-free repository alias:

```bash
bash "$repo/alpine/run.sh" --input "$sheet" --profiling-only --functional-pilot \
  --reads-root "$reads" --outdir "$project/test_runs" --run-name functional_pilot
```

The standard 006C smoke and integration-only modes are unchanged. The new mode
snapshots `conf/functional-pilot.yaml`, explicitly sets the agreed HUMAnN 3.9
thresholds, uses the existing MetaPhlAn `rel_ab` prescreen, and archives the
actual HUMAnN log and task command per sample. The 50% nucleotide subject
coverage limitation is deliberately retained. Default DIAMOND options are
verified against the runtime log. Both reference and software locks are unchanged.

For these tiny pilot inputs only, the new Nextflow profile retains 16 HUMAnN
threads but requests 32 GiB and 2 h instead of 64 GiB and 24 h. This is not a
full-depth resource benchmark. The functional-tables phase is one task (2 CPUs,
16 GiB, 2 h) for up to three samples; regrouping performance at cohort scale
must be evaluated later. No changes to acquisition/build or analysis concurrency.

After the upstream baseline output completes, the separate functional-tables
phase uses official HUMAnN utilities against native gene-family tables. The KO
and EC group files are the official, sealed utility mappings, passed explicitly
via `--custom` (not a newly curated gene database). Reactions use the bundled
`uniref90_rxn` grouping, which skips the mapping's EC metadata column. This
reaction abundance is a regrouped gene-family sum, not a reconstruction of
internal HUMAnN reaction scores. Regrouping retains UNMAPPED/UNINTEGRATED and
UNGROUPED when present. A gene family can map to multiple groups, so sums across
KO/EC/reactions need not equal UniRef totals. CPM uses each table's own community
(unstratified, including special features) total, applied also to stratified
rows; it is not a separate per-species denominator. Zero denominators yield zero.
Pathway coverage is never normalized. Tables preserve native feature labels,
including strata, zero-fill absent features, and use exact sample IDs in CSV
order for merged columns. Per-sample regrouped files stay in task work, not the
published results. The original native files are copied without transformation;
normalized per-sample and merged tables are separate files.

`results/functional_humann_3.9/` is the new output location; legacy upstream
`results/humann/humann_v37/` contains the unchanged CLI-contract naming and old
relative-abundance outputs, which are NOT the intended production matrices.
The new folder includes `per_sample/`, `merged/` (11 TSVs), `logs/`,
`KNOWN_LIMITATIONS.txt` and `validation.json` (including native and merged file
checksums, mapping checksums, per-sample effective settings and denominators).
If any input/sample/log/normalization validation fails, no success marker is
emitted. The controller only reports FUNCTIONAL_PILOT_COMPLETED after publication.

## Scientific limitation

Original HUMAnN 3.9 nucleotide coverage pools alignment positions by UniRef
family and overwrites sequence length on each hit, which is order-dependent for
references of different lengths sharing a family. The developer report is
https://forum.biobakery.org/t/output-depends-on-read-order-due-to-ambiguous-protein-length-assignment-in-blastx-coverage/8090 .
Our toy test showed five differing reads of 21,000 and one new family, not an
upper bound on impact. Downstream KO, EC, reaction and pathway outputs can
inherit this issue. The same relevant code is in HUMAnN 3.8. The official 3.9
release and 50% filter are retained for preliminary results; do not describe
cysteine-degradation genes as independently validated or as activity/H2S
production. Before final inference/publication, evaluate sensitivity to the
coverage bug and validate the targeted gene reference independently.

Next: research MetaPhlAn read-stat/unclassified profile from the same mapping,
bacteria-only matrices (007B), production preprocessing, full-depth benchmark,
and cohort analysis. Fresh-install automatic reference acquisition remains
unvalidated on Alpine. Do not remove the three-sample safeguard yet.
