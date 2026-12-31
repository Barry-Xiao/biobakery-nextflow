# bioBakery Alpine project

This scaffold keeps project configuration and runs separate from the software
repository, original FASTQs, installed containers and reference databases.

- `config/site.env`: required paths, account, sequencing layout, release choices.
- `config/resources.json`: per-phase CPU, RAM, walltime and concurrency.
- `config/preprocessing.json` and `config/profiling.yaml`: executable scientific
  profiles copied from validated repository defaults.
- `config/CONFIGURATION.md`: settings, constraints and current limitations.
- `samplesheets/`: cohort and optional benchmark sheets/selection records.
- `runs/`: managed analysis history and results.
- `project.json`: initializer completion marker and project schema; do not edit.

Fill the required site settings and retain the validated scientific profiles.
Do not put original reads, SIF files or reference database installations in
this project. Use shared paths accessible from compute nodes. The initializer
never downloads databases, builds containers or submits jobs.

## Commands

Install the CLI once with `uv tool install --editable .` from the software
repository using a supported Python interpreter, or use editable pip in a
virtual environment. See `alpine/docs/010A-2-cli.md` for setup. Run these
from the project directory:

```bash
biobakery-alpine samples
biobakery-alpine pilot --count 5
biobakery-alpine db status
biobakery-alpine container status
biobakery-alpine check --input benchmark.csv
biobakery-alpine run --input benchmark.csv --name benchmark
biobakery-alpine status
```

`--project PATH` selects a project from elsewhere. `--help` on a command
lists its options. `run --plan-only` makes a separate planning snapshot
without submitting jobs; it is optional. Sample selection does not subsample
FASTQs. A subsequent full-cohort run may reuse compatible certified samples.
Missing databases are prepared by the analysis controller when DB_POLICY=auto.
Optional `biobakery-alpine db prepare` submits a reference-only job when
needed. Container status, check and submission verify the approved release
image hashes and managed installation evidence. Use `biobakery-alpine container prepare` only if images are missing; `--kind preprocessing` or `--kind profiling` selects one independently. Actual fresh container builds and live project-mode biological validation are still
required before research-data use. Do not copy this site.env into the repository
or use the legacy launcher to run this project.
