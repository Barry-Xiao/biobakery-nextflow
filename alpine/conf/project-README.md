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

This is the 010A-1a scaffold with 010A-1b read-only configuration validation.
Project-mode execution is delivered in subsequent increments. Do not run the legacy launcher against
these files or copy this site.env to the repository. The public
`biobakery-alpine` CLI will be provided separately.
