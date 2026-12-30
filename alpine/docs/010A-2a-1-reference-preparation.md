# Reference-only preparation (010A-2a-1)

`biobakery-alpine db prepare` is optional. Analysis with `DB_POLICY=auto`
already prepares missing references. Use `db status` to inspect the managed
release, or `db status --full` for a full checksum audit (compute node).

The command validates the project's database, profiling image, raw-read safety
and scheduler settings. No sample sheet or preprocessing image is required.
A ready compatible reference release is reused without submitting jobs or
creating a run. Missing or recognized interrupted preparation under `auto`
creates a private snapshot under `runs/infrastructure/db-*` and submits one
Slurm controller using the configured controller resources. Under `reuse-only`,
missing or incomplete releases are refused. Unknown/corrupt releases are never
replaced. The controller uses the saved project settings, checks the Git revision,
profiling image and reference lock, and calls the same reference acquisition and
construction workflows as normal analysis. It verifies the sealed release with
full hashes at the end. No analysis tasks, sample certification or cleanup run.

The command prints the run directory and Slurm submission output. Inspect the
saved `controller-*.out`, `controller-*.err`, `controller.exit` and
`ready-status.json` in that directory. Success requires exit 0 and a ready
release; `REFERENCE_PREPARATION_PASSED` is the controller marker. The ordinary
`status` command remains focused on analysis runs. If a preparation fails,
preserve its evidence, ensure its jobs have stopped, inspect the manager status,
and submit a fresh preparation command if the manager recognizes a resumable
state. Existing database manager locking/recovery rules apply. Do not launch
competing preparation controllers deliberately. A change in live project
configuration after submission does not change the saved settings.

Full-scale no-cache downloads are not established by synthetic tests. Network,
storage, external source availability and real Slurm/Apptainer behavior still
require validation. No change to v1.yaml or database manager algorithms.

## Container provisioning boundary

The repository currently has the two existing recipes and validation scripts,
but not the exact explicit package locks of the installed images. The profiling
builder additionally requires the pinned HUMAnN source archive (SHA256 in the
recipe) and diagnostic evidence. The preprocessing recipe can solve packages
when no previous image is specified; that is not an independent locked rebuild.
Do not regenerate a lock from today's package channels and label it the validated
v1 release. Collect the actual SIF sidecars and versioned build inputs first.
Container status remains checksum-only; release-aware status and `container
prepare` remain pending. The existing SIFs must not be rebuilt for the benchmark.
