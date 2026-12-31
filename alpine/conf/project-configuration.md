# Project configuration (schema 1)

This guide accompanies the copied defaults. 010A-1c connects project
configuration to the existing launcher/controller engine. Live project-mode
integration validation and real fresh container construction are still
unverified. Approved release image hashes and managed installation evidence are enforced. Do not interpret a template value as a validated installation.

## Site settings

See the comments beside each setting in `site.env`. Replace the CHANGE_ME
placeholders relevant to the operation. The file is parsed as literal KEY=value
assignments, not sourced as shell code. No quoting, export, shell commands,
variable expansion, unknown or duplicate keys. Blank lines and comments are
allowed. Keep paths logical and @-free. `RUN_ROOT` is derived from the
project. The legacy `QUEUE_SIZE`, `BIND_ROOTS` and per-tool database placeholders
are deliberately absent; they are not independent project settings. The
repository's legacy template is separate. The adapter derives the internal
queue setting from the analysis resource configuration, leaves the unused
legacy bind-roots slot empty, and retains explicit read-only bind planning.
The configuration loader never reads legacy `alpine/site.env` or takes settings
from environment variables. The project marker and managed directories must
exist; project configuration files must be independent regular files, not links.

Validation is operation-specific: sample-sheet generation needs the read root
and layout; pilot selection needs the read root but not the layout. Database
status needs only database settings. Container status needs only container
settings. Preparation requires configured raw paths to protect original reads
and the relevant Slurm and installation paths; container preparation also
requires the database path to protect it. Analysis needs raw, database,
container, scheduler, resource and scientific settings, but does not require
READ_TYPE for an existing sample sheet. Project analysis validates a native
CSV in samplesheets/, creates a run snapshot and uses the existing controller.
The public CLI exposes these operation scopes; see project README and
`alpine/docs/010A-2-cli.md`. Standalone database preparation is available;
container preparation is explicit and independent of sample analysis. Missing
databases are permitted with `auto`; `reuse-only` refuses preparation both at
submission and after queue waiting. A ready
release can be used read-only. Unknown or corrupt releases are refused by the
existing database manager.

## resources.json

JSON does not permit comments. All entries are required; no unknown keys or
extra science settings. `schema_version` must be integer 1. Each of the
`preprocessing`, `analysis`, `functional_tables` phases contains a `queue_size`,
`submit_rate_per_minute` and a `processes` map, with the exact process names in
the shipped template. Current validator constraints:

| Field | Meaning | Allowed values |
|---|---|---|
| queue_size | Outstanding child-job queue ceiling per phase | Integer 1-199 |
| submit_rate_per_minute | Submission throttle per phase | Integer 1-60 |
| cpus | CPUs requested per task | Integer 1-32 |
| memory_gib | Memory requested per task, GiB | Integer 1-250 |
| time_minutes | Walltime limit in minutes | Integer 1-10080 |
| max_forks | Maximum concurrent instances of this process | Integer 1 to queue_size for PREPROCESS_SAMPLE, check_reads, metaphlan, humann; exactly 1 for all other processes |

The copied JSON contains the defaults. For initial runs leave task allocations
unchanged unless account limits require otherwise. Walltimes over 1440 minutes
use the configured long QoS. Queue limits are pipeline policy, not a guarantee
of live scheduler capacity; account-wide limits include other jobs and the
controller. Database acquisition/construction have independent resources.
CPU/memory/time/concurrency changes are operational, not scientific identity.

## preprocessing.json

This file is the executable preprocessing profile, not the scientific design
record. The validated engine currently requires equality to its supported
profile. The project loader checks strict JSON value and type equality;
formatting-only JSON changes are allowed. The options below describe the defaults, not additional supported
alternatives. Keep the entire profile unchanged until new settings are
explicitly implemented and validated.

| Setting | Default meaning |
|---|---|
| schema_version | 1 |
| fastp_options | Right-tail quality trimming (4-base window, mean Q20), minimum 75 bases, disable poly-G trimming, qualified-base Q15, at most 40% unqualified bases, at most 5 N bases, mean quality cutoff 0 (disabled) |
| paired_adapter_detection | true; enable adapter detection for paired data |
| host_alignment | very-sensitive-local; Bowtie2 host alignment preset |
| strict_pairs | true; preserve synchronized paired reads |
| trf_options | Validated TRF parameter vector; retain exactly as supplied |
| trf_order | after_host |
| low_clean_reads | 5000000; QC warning threshold, reads |
| low_retention_percent | 50; QC warning threshold, percent |
| high_direct_human_percent_of_raw | 20; QC warning threshold, percent |
| low_mean_clean_length | 90; QC warning threshold, bases |

## profiling.yaml

The copied executable profile retains the original upstream parameter keys,
including historical version labels (`metaphlan_v3`, `humann_v37`); these do
not select the actual installed software versions. Preserve the pinned profile
and reference index. For this initial integration, the loader requires the
exact shipped profiling YAML bytes (including comments and formatting); it
does not introduce a new host YAML parser or allow additional arguments.
Do not add arbitrary CLI switches or change thresholds
until supported by validated configuration integration. The YAML itself documents
reference choices and the tool options, including identity/coverage percentages,
relative abundance output, MetaCyc pathways and UniRef90 search. QC runs in the
separate preprocessing phase; the profiling workflow must not repeat it.
HUMAnN 3.9 nucleotide subject-coverage order dependence remains documented;
functional results are preliminary. `scientific-target.yaml` in the repository
is a design record, not an executable project configuration.

## Immutable release inputs and run provenance

The reference lock `alpine/conf/references/v1.yaml` stays in the repository.
Do not edit or copy it into the project as a user setting. Existing installed
reference manifests belong to their installations. Legacy SIF checksum sidecars
are not required or read by project-mode verification. Original
container definitions, package locks, approved SIF identities and validation
records are archived independently in `alpine/containers/{profiling,preprocessing}/v1/`.
Keep earlier releases immutable; do not approve a newly built image by editing a
local checksum. Project-mode approval uses the selected release catalog and
measures actual SIF bytes. Original approved SIFs require no local sidecar. Managed builds require their own verified installation manifest, and compute controllers independently rerun release probes once before use. See `alpine/docs/010A-2a-3-container-prepare.md`. Project configuration snapshots and verified biological identities are
captured per run. The exact site.env, resources.json and scientific profile
bytes are recorded in the run identity, alongside the generated internal
settings, reference lock and sample sheet. Configuration changes affect only
new submissions. Scientific profile bytes remain part of sample compatibility;
format-only preprocessing edits can therefore prevent reuse.
