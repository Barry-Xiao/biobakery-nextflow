# Reference databases on Alpine — Update 006B-2

## 006B-2: build and seal the audited release

The Alpine source audit (job 38317188) passed all five component tasks. The
new v1 lock pins the eight observed SHA256 digests; six additionally match
upstream/developer-published MD5. ChocoPhlAn v3.1 and PhiX retain observed-only
checksum provenance. This is an approved byte identity, not independent
authentication. The earlier candidate lock fingerprint is retained explicitly
for adopting the old audit records. `build_enabled: true` enables construction,
not analysis; `DATABASE_READY` is written only after final full verification.

**Apply 006B-2 on top of 006B-1; do not rerun the old candidate audit with the
new lock.** Keep the original audit sources and reports. No SIF rebuild is
needed. In `alpine/site.env`, use the same DB_ROOT, DB_VERSION=v1 and RUN_ROOT
used in the successful audit. PROFILE_SIF must be the absolute verified
@-free path of the production profiling SIF with its `.sha256` sidecar.
Set NXF_VER=25.10.2 and use the matching Alpine module.

From the verified @-free repository alias, run:

```bash
python3 -m unittest discover -s alpine/tests -v
module load slurm/alpine
bash "$PWD/alpine/bin/run_reference_build.sh"
```

If PWD contains @, use the absolute logical alias instead of `$PWD`. The
launcher prints the run directory under `$RUN_ROOT/reference-build/build.*`.
The controller explicitly overrides NXF_VER, NXF_HOME, NXF_TEMP and NXF_WORK
after loading the Nextflow module. It submits the five build tasks, then a
separate sealing task. Only JSON task reports enter the Nextflow output cache.

The release-wide manager lock requires serialized construction (maxForks=1,
queueSize=1); it is separate from the two-task source acquisition workflow.
Benchmark-based resource requests (006B-3; not yet validated at these limits):

| Task | CPUs | Memory | Walltime | Default QoS |
| --- | ---: | ---: | ---: | --- |
| MetaPhlAn | 4 | 32 GB | 30 min | cpu-normal |
| ChocoPhlAn | 1 | 7 GB | 90 min | cpu-normal |
| UniRef90 | 1 | 7 GB | 30 min | cpu-normal |
| Utility mapping | 1 | 7 GB | 30 min | cpu-normal |
| Host index | 32 | 80 GB | 2 h | cpu-normal |
| Sealing | 1 | 1 GB | 1 h | cpu-normal |
| Controller | 2 | 4 GB | 7 d | cpu-long |

All construction/sealing tasks use `SLURM_QOS` (default `cpu-normal`); only
the seven-day controller uses `SLURM_LONG_QOS` (default `cpu-long`). Alpine
rejects `cpu-long` requests of 24 h or less (submission error 19). Do not run
overlapping builds.

These defaults use the successful Alpine build (controller 38509839, host
38518206). Host construction took 46m33s with 32 threads and sampled batch
MaxRSS 37.78 GiB; its eligible-to-start wait was 34h11m59s. Retain 32 threads
and allow about twice observed memory and walltime, rounded upward. MetaPhlAn
keeps its proven 4 threads and 32 GB (sampled peak 20.24 GiB). Smaller-memory
tasks use approximately four times sampled peak, rounded upward, with a 1 GB
minimum for sealing. Walltimes allow at least twice observed execution time,
rounded upward; mostly serial tasks use one CPU. If changing genuinely
parallel thread counts, adjust expected runtime before applying the walltime
margin. Controller resources separately account for Java and queue waiting.
Memory-based CPU allocation on Alpine can exceed the explicit thread request.

This is one benchmark using previously audited local archives, not a runtime
or memory guarantee. The direct-download fallback shares the construction
job's walltime today; slow or unavailable downloads may exceed the tuned
limits. Separate acquisition budgets are needed in the production integration
before treating these limits as fresh-install defaults. Use Slurm accounting
(including batch steps), e.g. `sacct -j JOBID --format=JobID,JobName,State,AllocCPUS,ReqMem,MaxRSS,Elapsed,Timelimit,TotalCPU`.
No reference lock, software lock, scientific options, source checksums,
manager/builder logic or concurrency is changed. A valid sealed v1 does not
need to be rebuilt. These settings do not change sample-analysis resources.

Sources are copied into each manager staging bundle from the audited cache
without hardlinks and rehashed before use. This intentionally retains an
independent copy of the original archives under v1, so the completed release
does not depend on `.v1-source-audit`. If no candidate cache exists for a
component (e.g. a fresh installation), the builder can acquire the exact
locked source directly; any mismatch stops. An existing candidate component
with invalid identity, missing files, or changed bytes stops rather than
triggering a replacement download. Keep the audit cache until v1 and the
biological pilot pass, and archive the final release including source files.

The builder runs scientific construction in the checked profiling SIF,
using fixed `/stage`, `/code` and `/lock` binds, `--cleanenv`, `--no-home`,
explicit `/opt/bb/bin` tools, and actual software/version and SIF checksum
checks. It uses a manager-owned `build-work/` directory within staging,
not the ordinary Nextflow work tree, to extract or build generated files.
A recognized interrupted build may restart only its generated scratch;
retained sources and all completed bundles are preserved. Unknown scratch
identity, unexpected staged data, or checksum mismatch stops. After successful
validation, generated data are renamed into `data/` and verified against the
validation report; only then is the recognized scratch removed. The manager
creates the component receipt and atomically publishes the bundle.

Component tests: exact host FASTA counts and prefixed identifiers, six large
index parts, complete Bowtie2 index name inventory, and three reference-derived
read alignments (human cross-mapping is acceptable, PhiX must map to PhiX);
MetaPhlAn archive inventory, metadata load, index inspection and marker read
alignment; ChocoPhlAn exact archive member count and gzip/FASTA-header checks;
DIAMOND dbinfo; all utility-map compressed streams and required mapping rows.
The official MetaPhlAn 4.1.1 source confirms bz2 pickle loading and the
plain-text mpa_latest format. Keep its viral FASTA uncompressed as well as
the original compressed file. Full MetaPhlAn/HUMAnN/MinPath profiling and
read-only analysis configuration remain separate subsequent tests.

Monitor `controller-*.out`, `controller-*.err`, `nextflow.log` and task
`.command.err` in the printed run directory. Failed command logs remain under
`$DB_ROOT/v1/.staging/<component>/build-work/`; a retry may discard only that
recognized scratch. A successful run reports:

```text
REFERENCE_DATABASE_BUILD_PASSED (v1 sealed; biological profiling pending)
```

`summary.json` and `reports/release.json` must agree on state `ready`.
Inspect the release using the manager status command; full `verify` may be
run on an allocated compute node and rereads every file. Sealing already
performs full verification. Do not manually modify a sealed release.
If a build fails, inspect the actual task error and stage before retrying;
no blanket deletion is necessary. Re-running the same launcher skips
validated components. Automatic analysis initialization is still 006C.

## Historical 006B-1 audit instructions (for the old lock only)

## 006B-1: source audit before production preparation

006A passed on Alpine according to the user. 006B is being staged: 006B-1
checks the source bytes and real archive layout before 006B-2 builds and
publishes indexes. This is intentionally not a production preparation workflow.
At 006B-1, `build_enabled: false` prevented any audit from creating `v1/DATABASE_READY`.
The analysis launcher and SIF are untouched. Do not run the standalone prototype.

New independently checked evidence (2026-12-23): both MetaPhlAn archive MD5s
are in the official server's [metadata directory](https://cmprod1.cibio.unitn.it/biobakery4/metaphlan_databases/)
and [Bowtie2 directory](https://cmprod1.cibio.unitn.it/biobakery4/metaphlan_databases/bowtie2_indexes/).
The [bioBakery developer response of 2022-02-28](https://forum.biobakery.org/t/error-for-running-humann3-with-demo-and-upgrade-database/3215)
publishes MD5 `da9359b6f09ff8ae49f01d0e4cf7281e` for the exact UniRef90 archive
and `ac2a21ebb2b4f10f656b015fe5d07d93` for the exact full mapping archive.
Its ChocoPhlAn checksum refers to the older **v296** archive, not our v201901_v31
archive; do not reuse it. The candidate lock records the two additional MD5s as
`audit_md5` checks, not as finalized production source hashes. Both NCBI human
assembly MD5 sidecars are fetched from the versioned RefSeq directories.
ChocoPhlAn v201901_v31 and PhiX remain without independently confirmed expected
hashes. The audit reports observed SHA256, which needs explicit scientific
review and acceptance before pinning. A first-observed digest is not independent
authentication. A matching MD5 is a corruption/version check, not a signature.

### Run on Alpine, not on the personal computer

Keep the existing `alpine/site.env`. Set `DB_ROOT` and `DB_VERSION=v1` there,
using the verified @-free alias, and ensure `RUN_ROOT` is also an @-free
absolute path outside the repository and database release. If site.env has not
yet been created, copy `alpine/conf/legacy-site.env.example` to it and edit the relevant
settings. No legacy per-tool database locations are needed for this audit.
Use the same logical alias when entering the repository; do not canonicalize
with `readlink -f`. The launch script reads the site settings and submits a
controller job. Nextflow 25.10.2 submits the five component jobs through Slurm.
Only reports are published into Nextflow's run directory; large files are kept
under DB_ROOT, not staged into Nextflow work or copied into Git.

First run the small preflight (HEAD for large files; GET for checksum manifests
and PhiX; all HTTPS, no TLS bypass):

```bash
module load slurm/alpine
bash alpine/bin/run_reference_audit.sh probe
```

Look in the printed run directory for `controller-*.out`, `controller-*.err`,
`nextflow.log` and `summary.json`. A successful probe prints
`REFERENCE_SOURCE_PROBE_PASSED`. A failed HEAD does not necessarily mean a
file is unavailable; inspect the actual server response rather than change URLs
or disable certificate checks. The probe does not download large archives,
create the candidate cache, or publish a release. HEAD success is not a content
or checksum validation of an archive.

After a successful probe and confirmation of available scratch quota, run:

```bash
bash alpine/bin/run_reference_audit.sh audit
```

This explicitly starts large downloads, with two simultaneous Slurm tasks at
most, 2 CPUs/8 GB per job, up to 48 hours per audit task (initial estimates),
and a 7-day controller. Audit validates the published checksums where available,
records SHA256 and MD5, streams tar inventories without extracting, validates
outer gzip CRC, checks required names and rules, and checks human FASTA counts
and sizes and exact PhiX accession/length. It does not load pickles, validate
every pangenome's inner gzip stream or inspect actual indexes yet. Source
archives are retained outside v1 in `$DB_ROOT/.v1-source-audit/<component>/sources/`.
Each component has a stable lock, identity and `audit.json` report. On rerun,
completed audited files are rehashed and checked without downloading them again;
missing/corrupted completed candidates stop. An interrupted checksum-protected
source may resume with curl byte ranges, then must pass its expected digest.
If an unpinned source is interrupted, the script deliberately refuses to append
to the existing nonempty `.part`; inspect and relocate only that partial file
before retrying. No implicit deletion or certificate bypass. An unrecognized
cache or changed candidate identity requires manual inspection. A source audit
is not production validation. It never seals a release or enables the v1 lock.

Return the small `summary.json` (or paste it if file transfer is unavailable)
from the successful audit; do not transfer the archives. 006B-2 will review
those actual byte hashes/layouts, implement approved source adoption into the
manager's staged bundles (reusing rather than re-downloading the audited
archives), use the validated profiling SIF for index construction and functional
checks, and only then finalize v1. Adoption was not implemented by 006B-1; keep
the candidate files. Current download sources and candidate archive layouts may
still fail on Alpine. If so, send the first failing task's `.command.err`,
`.command.log`, and controller output, not just the final Nextflow error.
The original production manager, SIF and analysis launcher are unchanged.

### Local validation of 006B-1

14 source-audit tests passed with mocked downloads and tiny archives. No network
or production source bytes were accessed by these tests. Actual Nextflow/Slurm
execution and server availability remain to be verified on Alpine; Nextflow
was not installed in the development container and GitHub could not be resolved
from it. These limitations are why the next Alpine command is the small probe.

## Historical scope (006A foundation)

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

The four old individual database paths in `legacy-site.env.example` are ignored by
006C-1 preflight and remain in the example only for the legacy smoke controller
until 006C-2 replaces its path handling. `DB_ROOT` and `DB_VERSION` are consumed
by the reference launchers and 006C-1 preflight. Do not change a sealed release
to satisfy any legacy path. The production entry point will remain the
sample-sheet launcher. See `LAUNCHER_PREFLIGHT.md` for the 006C-1 test gate.

## Reference specification and version policy

`alpine/conf/references/v1.yaml` is JSON-compatible YAML (JSON syntax, which is a
YAML 1.2 subset). This deliberately avoids adding PyYAML to the host Python
requirements; the manager uses only the Python standard library (Python >=3.9,
Alpine Linux). Do not convert it to indentation-style YAML. The raw bytes of the
lock are SHA256-hashed, so even formatting edits invalidate a prepared release.
Once v1 is finalized in 006B, do not edit it in place; create a new version for
scientific or construction changes. Only v1 is currently supported.

The reference release specifies full GRCh38.p14 and T2T-CHM13v2.0 RefSeq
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
contains the three named archives. The HTTPS endpoints, checksum evidence and
archive inventory were confirmed by the successful 006B-1 Alpine source audit.
All eight actual observed SHA256 values are now in v1. Real construction and
biological profiling remain to be tested on Alpine.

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
and `authorize-rebuild NAME` are enabled by the 006B-2 v1 lock. Synthetic fixtures use an
independent test-only lock supplied to the Python class, not the production CLI.
The manager currently serializes writers using Linux `flock` over the release
and holds the lock across the builder command. A busy process is reported rather
than queued. The lock descriptor is inherited by the direct builder process to
reduce the risk of release during an interrupted manager; builders must not
spawn detached writers, and actual filesystem/Slurm interruption behavior must
be tested on Alpine. Never unlink a lock file (that can split the lock domain).
Nextflow 006B-2 serializes release-writing tasks. Separate component locks and
atomic manifest merging would need testing before allowing parallel writes.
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
biological validity or actual SIF identity. 006B-2 implements those checks; actual Alpine execution remains pending.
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

## 006C-2 unified preparation

The unified controller first checks status. A ready release is reused without
submitting acquisition or construction jobs. A recognized incomplete release
is initialized with the existing manager, then `acquire_reference_sources.nf`
uses two independent component cache locks under the manager's shared release
guard. The 48-hour, 2 CPU, 8G cpu-long acquisition budget is separate from the
short 006B-3 build limits. Pinned source archives and sidecars are independently
verified; recognized cached partial downloads can resume using the existing
fetch routine. Previously finalized sources in recognized interrupted stages
can be copied into the cache. Existing candidate audit sources are reused when
valid. The cache `.v1-source-cache` remains outside the release and is retained;
no automatic cleanup. This may require additional archive storage. A partial
legacy-stage download that has not become a final file may need reacquisition
into the new cache. Unknown/mismatched caches stop; inspect rather than delete.

The unified build invokes `--require-acquired`, so it verifies/copies existing
bytes and never starts network transfers inside short construction jobs. It
uses the existing exclusive release guard and unchanged production lock. The
standalone development build command still has its legacy acquisition fallback;
do not use it for new automatic installations. The unified acquisition cache
path has synthetic validation only until a fresh-install Alpine test. Do not
rebuild an existing valid release just to exercise this path. See
[PILOT_INTEGRATION.md](PILOT_INTEGRATION.md).
