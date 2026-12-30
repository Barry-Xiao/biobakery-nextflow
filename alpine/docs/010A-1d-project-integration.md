# 010A-1d: project lifecycle regression

This increment adds a synthetic integration test; it does not change runtime,
scientific settings, release specifications, sample identities or deletion
policy. Apply after 010A-1c.

```bash
python3 -m pytest alpine/tests/test_project_integration.py -q
python3 -m pytest alpine/tests -q
```

The test initializes two independent projects with the same synthetic PE/SE
reads, placeholder SIFs with checksums, and an actual sealed, tiny reference
manager fixture. The fixture lock and mapping inputs are private temporary
files, not the production reference lock. It invokes real project submission,
snapshot validation, reference preflight and provenance, sample planning,
physical import, certification, aggregation and automatic cleanup helpers.
It covers:

- fresh processing in project A;
- fresh processing of the same sample in project B, without discovering A;
- successful mixed reused/new processing in B, with aggregation and cleanup;
- resource-only edits in A followed by mixed processing and a simulated
  aggregation failure, with no deletion;
- a new run in A recovering both certificates, including the one imported
  from its cleaned pilot, then aggregating and cleaning successfully;
- immutable settings after a live configuration file becomes invalid;
- poisoned inherited paths and a malformed legacy repository site.env;
- unchanged historical run trees, original fixture reads, and sealed database
  inventory (content, inode, size, mode, mtime and ctime, excluding atime).

The fixture supplies synthetic task outputs, trace rows, exit files and
scheduler responses. MultiQC and HUMAnN table-tool calls are simulated.
The Python helper sequence models the controller; the shell EXIT trap is
simulated explicitly. No actual Slurm submission, Nextflow DSL execution,
Apptainer execution, network acquisition or real biological processing occurs.
The existing 010A-1c shell simulations separately exercise reference preparation
and reuse up to the mount probe. A complete live Alpine run using the eventual
public CLI is still required before the research-data benchmark. Full-scale
fresh reference download without cached sources also remains unverified.
