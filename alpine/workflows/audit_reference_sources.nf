// 006B-1 development entry point. No sample analysis, no production release.
nextflow.enable.dsl=2

params.db_root = null
params.db_version = 'v1'
params.audit_mode = 'probe'
params.audit_script = null
params.report_dir = null

process AUDIT_REFERENCE_SOURCE {
    tag "${params.audit_mode}:${component}"
    cache false
    publishDir params.report_dir, mode: 'copy', overwrite: false

    input:
    val component

    output:
    path "${component}.json"

    script:
    """
    export PYTHONNOUSERSITE=1
    unset PYTHONPATH PYTHONHOME
    python3 -c 'import sys; assert sys.version_info >= (3, 9); print(sys.executable, sys.version, file=sys.stderr)'
    curl --version >&2
    python3 '${params.audit_script}' \\
        --db-root '${params.db_root}' \\
        --db-version '${params.db_version}' \\
        --component '${component}' \\
        --mode '${params.audit_mode}' > '${component}.json'
    """
}

workflow {
    // Explicit conservative path validation protects the host shell and avoids
    // @-containing aliases. No parameter is interpreted as a shell fragment.
    [params.db_root, params.audit_script, params.report_dir].each { p ->
        if (!(p instanceof String) || !(p ==~ /\/[A-Za-z0-9_.\/-]+/)) {
            error 'Reference source audit requires safe absolute paths'
        }
    }
    if (params.db_version != 'v1' || !(params.audit_mode in ['probe', 'audit'])) {
        error 'Unsupported development reference version or audit mode'
    }
    AUDIT_REFERENCE_SOURCE(Channel.of('host', 'metaphlan', 'chocophlan', 'uniref90', 'utility_mapping'))
}
