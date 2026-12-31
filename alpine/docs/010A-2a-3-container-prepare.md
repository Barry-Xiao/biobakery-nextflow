# 010A-2a-3: independent managed container preparation

Requires 010A-2a-2-revised. Project mode only; legacy development scripts and
historical release inputs remain intact. No change to the scientific profiles,
reference lock, certificate schema, or biological processing identity.

## Public interface

From an initialized project with configured external paths:

```bash
biobakery-alpine container status
biobakery-alpine container status --kind preprocessing
biobakery-alpine container status --kind profiling
biobakery-alpine container prepare
biobakery-alpine container prepare --kind preprocessing
biobakery-alpine container prepare --kind profiling
```

Status is read-only; `--kind` selects an independent release. Preparation
needs configured raw and reference paths for overlap protection, the selected
image destinations and normal Slurm account/partition/QoS; Nextflow and
existing reference data are not required. A ready original or managed image
requires no build job. Each missing selected image gets its own immutable
snapshot and dedicated Slurm job. All selected destinations are checked before
submission. An unknown image, corrupt installation, or orphan installation
manifest is refused; never overwrite it or manually edit evidence to pass.
No automatic container builds occur during analysis. Reference preparation
remains independent and unchanged.

## Release inputs

Each `alpine/containers/<kind>/<version>/release.json` hashes the archived
inputs, `managed.def` and `build.json`. Preprocessing uses the original 144
package final explicit lock, archived embedded scripts and its own self-test.
Profiling uses its 544 package explicit lock, fixed `/opt/bb` prefix and
SHA256/size-locked official HUMAnN source from PyPI; dependency installation is
bypassed as in the original build. Both recipes use the recovered OCI base
digest; there is no floating tag or dependency solve and no historical audit
or diagnostic directory dependency. The historical definitions and evidence
are retained. A future release must provide its own compatible recipe and
validation plan; this builder's input/probe contract is not evidence that a
new release works.

The initial build allocations are 4 CPUs, 16 GiB RAM and 240 minutes per
container, on the configured normal QoS (separate from analysis resources).
`build.json` also declares conservative initial local free-space thresholds
of 10 GiB for preprocessing and 20 GiB for profiling. These are safeguards,
not measured peak-space requirements. Actual registry/package availability,
network access, free space, fakeroot support and scheduler policies remain
site-dependent. No full fresh container build has been performed in this
increment. Do not claim bitwise reproducibility; even the same package
inventory may yield different SIF bytes.

Apptainer fakeroot build temporary/cache/home paths must be on verified local
scratch. Prefer CURC's documented `SLURM_SCRATCH`, then `SLURM_TMPDIR` or
`/tmp` only if the actual path is accessible, @-free, separate from protected
paths, `findmnt` identifies ext4/xfs/btrfs, and free-space checks pass. No
assumption that a configured variable is local. Refuse if no suitable path.
See https://curc.readthedocs.io/en/latest/compute/filesystems.html and
https://apptainer.org/docs/admin/latest/installation.html (fakeroot/network
filesystem restrictions). Persistent run logs include `local-build-storage.json`.
Local cleanup is restricted to the exact private directory created for this
build, with device/inode and mount checks; leave it if safety cannot be
established. CURC job-local scratch is normally purged after the job ends.

## Validation and approval

`container_release.py` remains the single project approval boundary. Exact
original SIF bytes are still recognized without any new manifest or legacy
`.sha256` file. A managed build must finish Apptainer's build-time tests,
rerun the release self-test on the candidate SIF, independently export its
actual Conda inventory, measure its actual executable hashes, check actual
software versions, base digest, and compare profiling Python inventory and
pre/post HUMAnN aligner hashes or preprocessing embedded script bytes as
appropriate. The candidate digest is measured before/after validation and
rechecked at publication. Any mismatch stops before publishing an image.
The actual release probes are version-specific, not combined across kinds.

A new approved image has `<SIF>.installation.json` with the actual image
hash, selected release hash, locked build-input hashes, and complete measured
validation outputs. A checksum, success flag or incomplete manifest alone
cannot approve an image. The installer account and filesystem administrators
are trusted; this local evidence is not cryptographically signed or a remote
attestation. In particular it is not a sandbox for malicious images. The
queued compute controller independently reruns managed-image validation once
before analysis/reference preparation; original archived images use their
previously validated identity and do not incur repeated self-tests. Normal
per-task in-image checks continue. Status/check inspect recorded installation
integrity, not live tool behavior. The actual image SHA256, not the manifest
or validation record, is part of sample reuse identity.

## Publication and recovery

One destination-specific preparation lock protects cooperating jobs, including
other projects. No overwrite: publish staged independent files on the target
filesystem using exclusive hard links, remove only the temporary link, and
verify the final installation. The manifest is published first; an interruption
between the manifest and image is a recognizable orphan that blocks retry.
An already ready image may be reused by a waiting job. A busy lock, failed
build, validation mismatch, interrupted publication or unsafe destination
requires review; no destructive automatic recovery. Preserve original SIFs.

Runs and evidence are saved under `runs/infrastructure/container-<kind>-*/`:
`project-site.env`, `settings.env`, `snapshot.json`, `controller-*.out/.err`,
`controller.exit`, `local-build-storage.json`, `build/build.log`, staged
inputs, candidate SIF, probe stdout/stderr, `validation.json`, and (after
successful publication) `installation-complete.json`. The candidate and
persistent infrastructure artifacts are deliberately retained for diagnosis;
this may use extra shared storage. The normal analysis cleanup does not delete
these directories. If publication fails, preserve them and inspect before
selecting a new empty destination or authorizing any manual recovery.

## Validation scope

Synthetic tests exercise the actual snapshot, locking, publication and
approval code; Slurm, registry downloads, Apptainer build/test and tool output
are simulated. Real independent construction and an end-to-end analysis with
such an image are not yet validated. The existing original SIFs and sealed
reference release should be reused unchanged for the upcoming benchmark.
