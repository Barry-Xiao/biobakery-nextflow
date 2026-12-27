# Source only after module loading; all changes are scoped to launcher/job.
# Run/phase directory already validated and outside raw/reference trees.
bb_runtime_env() {
    local base=$1 p
    [[ $base =~ ^/[A-Za-z0-9_./-]+$ && $base != / ]] || return 2
    export NXF_VER=25.10.2 NXF_HOME="$base/nxf-home" NXF_TEMP="$base/nxf-temp" NXF_WORK="$base/work"
    export APPTAINER_CACHEDIR="$base/apptainer-cache" APPTAINER_TMPDIR="$base/apptainer-tmp"
    export NXF_APPTAINER_HOME_MOUNT=false
    export TMPDIR="$base/tmp" TEMP="$base/tmp" TMP="$base/tmp"
    export PYTHONNOUSERSITE=1
    unset PYTHONPATH PYTHONHOME APPTAINER_BIND APPTAINER_BINDPATH SINGULARITY_BIND SINGULARITY_BINDPATH
    # Unexpected user-injected container environment or mount controls are
    # not inferred to be safe. Report names only (values may be sensitive).
    local unexpected
    unexpected=$(env | cut -d= -f1 | grep -E '^(APPTAINERENV_|SINGULARITYENV_|(APPTAINER|SINGULARITY)_(HOME|NO_MOUNT|WRITABLE|WRITABLE_TMPFS|WORKDIR|OVERLAY|MOUNT|CONTAIN|CONTAINALL|PWD))' || true)
    if [[ -n $unexpected ]]; then printf 'Unexpected container settings; inspect before proceeding:\n%s\n' "$unexpected" >&2; return 2; fi
    mkdir -p "$NXF_HOME" "$NXF_TEMP" "$NXF_WORK" "$APPTAINER_CACHEDIR" "$APPTAINER_TMPDIR" "$TMPDIR" "$base/var-tmp"
    for p in "$NXF_HOME" "$NXF_TEMP" "$NXF_WORK" "$APPTAINER_CACHEDIR" "$APPTAINER_TMPDIR" "$TMPDIR" "$base/var-tmp"; do
        [[ -d $p && -w $p && -x $p ]] || return 2
    done
}
