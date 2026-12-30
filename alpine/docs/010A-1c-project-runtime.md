# 010A-1c: project configuration to execution engine

This increment connects the read-only project loader to the existing
full-depth engine. The public CLI is still a separate increment. Do not
submit actual research samples before the planned live integration test.

## Internal developer entry point

`bash /absolute/alias/repo/alpine/project_run.sh --project /absolute/project --input cohort.csv --run-name example --plan-only`

The input is a CSV basename in the project's samplesheets directory. With
`--plan-only` it creates a plan snapshot, validates host tools, and, when a
sealed reference is ready, renders/checks the existing Nextflow configs. It
never submits a job or prepares missing references. Without `--plan-only` it
submits the existing full-depth controller. `--no-reuse` is supported for
execution; explicit external reuse sources, alternate run roots and alternate
resource paths are intentionally not exposed by the project adapter. Legacy
`alpine/run.sh` remains separately available; do not use it for project mode.

## Configuration contract

- The project loader captures the literal site configuration and exact
  resource/scientific profile bytes once. It does not source shell code or
  consult the repository's alpine/site.env. The adapter uses an explicit
  settings dictionary, not ambient site values.
- The managed run is in project/runs/analysis. `QUEUE_SIZE` is internally
  derived from the analysis resource queue; rendered phase configurations
  retain their own resource allocations. The legacy `BIND_ROOTS` slot is
  empty; project preflight does not validate broad bind roots. Explicit
  mount planning and existing read-only raw/reference mounts are unchanged.
- Run identity includes the declared project path and hashes the exact
  project-site.env, resource and scientific profile snapshots plus the
  existing generated settings, sample sheet, reference lock and other
  engine inputs. Legacy snapshots retain the original inventory. No
  sample certificate schema, reference lock or biological processing
  version change. Existing scientific byte-based reuse identity is retained.
- The controller uses only the immutable copies, checks derived settings
  and paths again, and sources only the generated settings.env. Changes to
  live project config after submission cannot authorize another database
  preparation route. The queued-run preflight rechecks the pinned reference
  and SIF identity and enforces the captured DB_POLICY before initialization.
- Missing or interrupted references under auto use the existing acquisition
  and construction workflows. Reuse-only refuses preparation. An initially
  ready release that changes while queued is refused. Existing unknown or
  corrupted releases remain errors. No new download implementation.
- Host validation happens after snapshot creation. A failed validation or
  submission leaves an unstarted run for diagnosis, not a sample certificate.
  Recovery remains a fresh managed run. No silent retry or deletion.
- Historical reference audit/build utilities retain their explicit legacy
  configuration interface; they are not called by the project analysis path.
  The public standalone database/container preparation commands are later
  work, not separate acquisition implementations in this increment.

## Validation

`python3 -m pytest alpine/tests/test_project_runtime.py -q`

`python3 -m pytest alpine/tests -q`

The targeted runtime tests use private synthetic files, toy reference locks,
real database-manager metadata transitions and simulated Slurm/Nextflow.
They cover captured bytes and configuration changes, legacy independence,
plan-only, database policy, raw paths and controller reference routing. The
live mount probe and full biological/cleanup integration under the new project
interface remain to be tested; full-scale fresh reference acquisition without
cache is not claimed. Existing SIFs and sealed reference installations should
not be rebuilt or downloaded for these tests.
