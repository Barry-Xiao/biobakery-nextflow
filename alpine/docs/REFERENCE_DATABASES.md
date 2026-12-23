# Reference databases on Alpine — Update 006A

## Scope and status

006A implements the persistent database state/validation foundation, **not** the
Nextflow download/index tasks or automatic launcher integration. All production
writes are deliberately disabled by `build_enabled: false` in the candidate v1
lock. Do not edit that flag merely to get a build to run. No actual reference
files are required for the tests. The 005 Revised launcher and SIF remain
unchanged; do not run the earlier standalone download prototype.

006B will implement trusted component builders, validate URLs, archive layouts,
source checksum policy, actual software versions and resource needs on Alpine,
and test their Nextflow orchestration. 006C will connect automatic initialization
and read-only reference mounting to the existing launcher.

## User configuration (effective in 006C)

Set the following once in `alpine/site.env`:

```bash
DB_ROOT=/scratch/alpine/.xsede.org/YOUR_NAME/reference_databases
DB_VERSION=v1
```

The example assumes an ACCESS/XSEDE username. Verify the actual alias with
`ls -ld` on the host. Do not canonicalize the alias with `realpath` or
`readlink -f`. Other users can use their normal absolute paths if safe.
The manager rejects relative paths, traversal, `@`, whitespace, commas and
colons in `DB_ROOT`. It accepts a verified host alias as the root, but not
symlinks or hardlinks within the release. Do not put the DB under the Git
checkout or a transient Nextflow work directory. Check quota before preparation;
Alpine scratch is subject to purging, and references must later be archived.
No reference files need to be downloaded to the user's personal computer.

The four old database parameters in `site.env.example` remain required by the
existing smoke launcher until 006C. The new settings are documentation only in
006A. The user-facing production command will remain the sample-sheet launcher.

## Reference specification and version policy

`alpine/conf/references/v1.yaml` is JSON-compatible YAML (JSON syntax, which is a
YAML 1.2 subset). This deliberately avoids adding PyYAML to the host Python
requirements; the manager uses only the Python standard library (Python >=3.9,
Alpine Linux). Do not convert it to indentation-style YAML. The raw bytes of the
lock are SHA256-hashed, so even formatting edits invalidate a prepared release.
Once v1 is finalized in 006B, do not edit it in place; create a new version for
scientific or construction changes. Only v1 is currently supported.

The candidate release specifies full GRCh38.p14 and T2T-CHM13v2.0 RefSeq
assemblies, PhiX174 NC_001422.1, Bowtie2 2.5.5 large index, the corrected
MetaPhlAn Jun23 202403 database, full HUMAnN ChocoPhlAn v3.1, UniRef90 and
utility mappings. Actual compatibility is not established by names alone.

Source verification policies:

* `pinned_sha256`: expected digest of the exact bytes, checked during publication
  and full verification.
* `pinned_md5`: expected digest in the lock must match the retained official MD5
  file and downloaded bytes; SHA256 of the actual bytes is also recorded.
* `published_md5`: obtain and retain the official checksum file and check its
  unambiguous entry against the downloaded bytes; record SHA256 of both. Prefer
  pinning the actual published digest before production.
* `pending_sha256`: no independently verified checksum established yet; cannot
  be used when preparation is enabled.
* `record_sha256`: for sources for which a published digest cannot be obtained,
  an explicitly approved first-verified download with full content validation
  may record its SHA256. This is **not independent source authentication** and
  does not guarantee equivalent bytes in a clean rebuild. Archive the sources
  and freeze the observed SHA256 before the final production release; do not
  automatically bless new bytes.

Evidence reviewed: HUMAnN v3.9 official source `humann/tools/humann_databases.py`
(https://github.com/biobakery/humann/blob/v3.9/humann/tools/humann_databases.py)
contains the three named archives, with HTTP URLs; HTTPS equivalents remain
untested on Alpine. NCBI accessions are confirmed; official MD5 files must be
retrieved. MetaPhlAn metadata MD5 was rechecked at the official server; the
Bowtie2 archive MD5 is carried from the prior prototype and must be reconfirmed.
Required layouts/filenames and count rules are candidate checks from the
prototype and need real archive verification. No source is claimed downloaded.

## Release layout

```
DB_ROOT/
  .v1.prepare.lock                  # stable advisory lock; never unlink
  v1/
    database-manifest.json          # lock snapshot, component receipt hashes, phase
    DATABASE_READY                  # manifest SHA256 + lock SHA256, written last
    .staging/<component>/           # persistent manager-owned partial preparation
    host/combined_bowtie2/
      data/                         # actual index prefix human_combined
      sources/                      # original archives and official checksum files
      stage.json                    # preparation identity
      validation.json               # trusted builder's report
      component.json                # per-file size, mtime (seconds), SHA256
    metaphlan/mpa_vJun23_CHOCOPhlAnSGB_202403/{data,sources,...}
    humann/chocophlan/{data,sources,...}
    humann/uniref90/{data,sources,...}
    humann/utility_mapping/{data,sources,...}
```

Each component is a single atomically published bundle. Keep metadata and
retained source files outside `data/` so HUMAnN sees only its database files.
In 006B/C the exact tool paths must end in `data/`, for example the host prefix
`/db/host/combined_bowtie2/data/human_combined`, MetaPhlAn database directory
`/db/metaphlan/mpa_vJun23_CHOCOPhlAnSGB_202403/data`, and HUMAnN nucleotide
`/db/humann/chocophlan/data`. `/db` will mount the selected release (not its
parent). All manifests use relative inventory paths, not absolute build paths.

## Manager interface (development/maintenance, not ordinary analysis)

Use Python on Alpine with the existing checkout. These read-only commands
are available in 006A:

```bash
python3 alpine/bin/database_manager.py --db-root /scratch/alpine/SAFE_ALIAS/reference_databases --db-version v1 status
python3 alpine/bin/database_manager.py --db-root /scratch/alpine/SAFE_ALIAS/reference_databases --db-version v1 verify
```

`status` produces JSON (`missing`, `preparing`, `finalization_pending`, or
`ready`) and component statuses; it does not create directories or locks.
`verify` additionally rehashes every recorded byte (and source MD5 where
applicable), exits 0 only for `ready`, and does not change manifests. Exit 2
means invalid/unsupported/error, 3 means not ready (`verify` only), 4 means a
conflicting preparation holds the lock. `status` returns 0 for valid state
reports, **not** necessarily readiness. Consumers must check `state == ready`.

Write commands `initialize`, `build-component NAME -- COMMAND ...`, `finalize`,
and `authorize-rebuild NAME` exist for the next development stage, but refuse
all production writes under the current v1 lock. Synthetic fixtures use an
independent test-only lock supplied to the Python class, not the production CLI.
The manager currently serializes writers using Linux `flock` over the release
and holds the lock across the builder command. A busy process is reported rather
than queued. The lock descriptor is inherited by the direct builder process to
reduce the risk of release during an interrupted manager; builders must not
spawn detached writers, and actual filesystem/Slurm interruption behavior must
be tested on Alpine. Never unlink a lock file (that can split the lock domain).
Nextflow 006B must serialize release-writing tasks or implement/test separate
component locks and atomic manifest merging before allowing parallel writes.
Read-only checks acquire a shared lock when the lock file exists, but do not
create one for a relocated read-only release. The manager is cooperative, not a
security boundary against arbitrary external modification. 006C must ensure
no analysis runs during manual recovery and verify the actual read-only bind.

### Trusted component builder contract (for 006B)

The manager sets `REFERENCE_STAGE`, `REFERENCE_COMPONENT`,
`REFERENCE_VERSION`, `REFERENCE_LOCK_SHA256`. Each builder writes only within
its assigned staging bundle. The build must preserve recognized partial
archives and resume safely; the manager does not implement HTTP resume itself.
It requires the `data/` layout, exact source inventory under `sources/`, and a
`validation.json` with component identity, lock digest, actual checked software
version dictionary, actual builder SIF SHA256, and every required check in
`checks` set to boolean true. The trusted builder must actually perform those
checks before reporting success; 006A checks the report and byte integrity, not
biological validity or actual SIF identity. 006B must implement that proof.
Unrecognized staging-root files or links stop preparation. Within `data/`
and `sources/`, the trusted builder must recognize its own partial files and
refuse unexpected content; the manager checks the final inventory. Retain needed builder
logs separately (not in `data/` or unrecognized bundle files). The builder
cannot publish a bundle on failure. The manager records source and data hashes,
validates the required inventory, and atomically renames the bundle on the same
filesystem before recording its receipt hash in the release manifest. A receipt
left in a stage is checked fully before publishing; a valid published bundle
not yet registered is rehashed before adoption. Finalization full-verifies the
release and writes the ready marker last. A missing ready marker after sealing
is recoverable only if all registered component bytes are valid.

## Validation and manual recovery

Routine checks validate the expected lock, manifest/ready consistency, all
component identities, inventory, required files, sizes, and modification time
in whole seconds. This reads metadata for all files and small JSON records, not
the entire data. It cannot detect same-size corruption with preserved timestamp;
use full verification for archival/restoration, suspected corruption, or on
demand. The full check verifies SHA256 but does not rerun real alignments;
functional checks are run by the trusted builder. Preserve file timestamps
when restoring a release (`cp -a`, or suitable archive tooling). A timestamp
mismatch stops lightweight validation even if the full check passes; restore
verified recorded timestamps manually if appropriate, or request support, never
rewrite the manifest to hide a mismatch.

Missing/invalid registered bundles, changed lock fingerprints, unexpected files,
and invalid manifests stop the manager. It never deletes completed databases.
For a single bad registered component, after real preparation is enabled:

1. Stop all preparation and analysis jobs using that release. Inspect the
   component error and path. Back up the release manifest and marker for
   provenance. Move the bad bundle (and any stage for that component) to a
   separately named quarantine directory **outside v1**; do not move valid
   components. Also move `DATABASE_READY` outside v1 if present. Do not delete
   the `database-manifest.json` or stable lock file.
2. Invoke `database_manager.py --db-root ... --db-version v1 authorize-rebuild COMPONENT`.
   This checks that the recorded affected bundle is absent and fully verifies
   the surviving registered components. It records explicit authorization and
   changes the release to building. No data is removed by the manager.
3. Rerun preparation; only missing/authorized or recognized interrupted
   components need building. Finalize after success, and verify fully before
   reusing. Keep original archive and provenance if reproducing prior results;
   a new manifest digest reflects any rebuilt bytes.

Do not use this path to fix a lock mismatch; select the proper release or
relocate the entire conflicting release after inspection. Unknown content or a
crash before an identity record is written is deliberately not auto-adopted;
quarantine the unknown files after inspection. If the manifest itself is lost or
invalid, restore it from the archived copy or quarantine the entire release.
No automatic rebuild of an unrecognized nonempty directory is permitted.

## Synthetic tests

From the repository root on Alpine (no downloads, no SIF needed):

```bash
python3 -m unittest discover -s alpine/tests -v
```

These tests use temporary synthetic data and test-only version locks; they do
not touch the configured database root. Use an interactive compute allocation
for shared filesystem-specific tests. On a compute node, to test the actual
Alpine scratch filesystem instead of local `/tmp` (set USER2 on the host first):

```bash
TEST_TMP=$(mktemp -d "/scratch/alpine/$USER2/bb-db-test.XXXXXX")
TMPDIR="$TEST_TMP" python3 -m unittest discover -s alpine/tests -v
rmdir "$TEST_TMP"
```

The temporary directories created by unittest are removed automatically on
normal completion. If tests are interrupted, inspect leftovers before cleanup.
The tests cover state, checksum and manifest tampering, locking in separate
local processes, relocation, read-only behavior, recovery, and disabled real
preparation. They do not prove distributed Alpine `flock`/mount semantics,
remote archive availability, index construction, or biological profiling.

### Local validation record (2026-12-23)

All 29 new database-manager tests and 3 existing helper tests passed in
separate local test batches (full-suite tool runs were interrupted by execution
time limits). The fixtures used local temporary storage including tmpfs, not
Alpine shared storage. No production data or SIF were accessed.
