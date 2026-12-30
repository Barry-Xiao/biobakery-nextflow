# 010A-1b: centralized project configuration

Prerequisites: 010A and 010A-1a. This increment adds a read-only Python module,
`alpine/bin/project_config.py`. It deliberately does not change the legacy
launcher, Slurm controller, workflow inputs, run certificates, reference lock,
container builders or cleanup. Do not start a project-mode analysis yet.

`load_project(project, operation, alpine=...)` validates the initialized project
and returns the logical paths, literal settings, and (for analysis) the exact
read-once resource and scientific profile bytes. Settings and captured files
are immutable mappings. `run_root` and `samplesheets` are derived from the
project, not an environment variable. The `alpine` parameter is the trusted
software installation directory, not a user configuration field.

| Operation | Validates |
|---|---|
| samples | Project, site syntax, read root and layout |
| pilot | Project, site syntax and read root |
| db-status | Project, site syntax, database root/version/policy |
| db-prepare | Read root, database settings, scheduler, profiling SIF path |
| container-status | Project, site syntax, both SIF paths and declared versions |
| container-prepare | Read root, database root, scheduler, both SIF paths/versions |
| analysis | Read root, database, both SIF paths and sidecar presence, scheduler, resources and scientific profiles |

All scopes reject unknown or duplicate site keys, executable shell syntax,
unsafe relevant paths and incomplete/linked project structure. No automatic
fallback to `alpine/site.env`, no sourcing and no environment override. For
write-capable operations the relevant protected paths are checked for overlap
(including resolved aliases and existing ancestor identities); logical @-free
paths are retained. The initializer's directory structure is required. Analysis
can use an existing mixed-layout sheet without READ_TYPE; generation requires
paired or single. Actual sheet contents and raw-file identities are still the
existing execution engine's responsibility.

`reference_status()` calls the existing database manager in read-only mode.
`reference_plan()` is limited to analysis/db-prepare; it delegates state
interpretation to existing preflight, enforces DB_POLICY, checks write access
only for preparation and never creates directories, downloads or submits jobs.
`reuse-only` blocks missing and resumable releases; ready references may be on
read-only shared storage. Missing/empty auto releases plan preparation;
recognized interrupted metadata plans resume; unknown and corrupt state errors
propagate. A plan is not authorization for later writes: the controller must
revalidate policy and database state from the submitted snapshot, under existing
locks, before any preparation. Dedicated reference preparation resources stay
unchanged (acquisition queue 2, construction queue 1).

`verify_images()` delegates to existing SIF/sidecar SHA256 verification. This
is not proof that declared v1 images implement the corresponding software
release; release-specific verification and standalone build inputs are future
container-management work. Analysis requires images and sidecars to be present;
status and preparation may inspect missing paths. No actual container commands
are called in this module. Before scheduling any preparation/analysis jobs,
010A-1c must verify actual required images and host tools, preserve raw-path
and mount protection, and enforce existing runtime checks.

Scientific parameters are intentionally constrained to the already validated
profiles. Preprocessing compares strict JSON types/values with the engine's
supported profile; profiling compares exact shipped YAML bytes (no new host
YAML dependency or arbitrary option parsing). Resources use the existing schema
validator; every task time must be less than controller allocation. No science
or resource defaults change. Future support for different methods requires
explicit implementation and validation, not merely editing these files.

## Integration contract for 010A-1c

Use only captured project settings and bytes for project-mode preflight and
run snapshot creation. Do not load legacy site configuration or overlay shell
settings. Adapt internal queue/bind consumers without exposing legacy settings.
Snapshot database policy and declared release choices and recheck queued-run
identity. Keep reference lock and container release definitions in the repo;
use the same existing preparation and verification mechanism. Keep current
certificate compatibility and raw/reuse/cleanup safeguards. Revalidate paths
at the write boundary; this read-only loader is not a replacement for them.
An independent CLI, actual submission and integration tests follow.

## Tests

```
python3 -m pytest alpine/tests/test_project_config.py -q
python3 -m pytest alpine/tests -q
```

Tests use private synthetic fixtures and the existing reference manager with
both the shipped lock (metadata inspection only) and a tiny sealed fixture
release. No real reference downloads, SIF execution, Slurm submission or raw
writes. The full no-cache download at real reference scale remains unverified.
