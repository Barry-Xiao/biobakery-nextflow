// 006B-2 development entry point; no sample analysis.
nextflow.enable.dsl=2
params.db_root = null
params.db_version = 'v1'
params.manager = null
params.builder = null
params.profile_sif = null
params.report_dir = null
params.require_acquired = false

process BUILD_REFERENCE_COMPONENT {
    tag "${component}"
    cache false
    publishDir params.report_dir, mode: 'copy', overwrite: false
    input:
    val component
    output:
    path "${component}.json"
    script:
    def acquisition = params.require_acquired ? '--require-acquired' : ''
    """
    export PYTHONNOUSERSITE=1
    unset PYTHONPATH PYTHONHOME
    python3 '${params.manager}' --db-root '${params.db_root}' --db-version '${params.db_version}' \\
        build-component '${component}' -- python3 '${params.builder}' \\
        --db-root '${params.db_root}' --db-version '${params.db_version}' \\
        --image '${params.profile_sif}' --threads '${task.cpus}' ${acquisition} > '${component}.json'
    """
}

process SEAL_REFERENCE_RELEASE {
    tag "${params.db_version}"
    cache false
    publishDir params.report_dir, mode: 'copy', overwrite: false
    input:
    path component_reports
    output:
    path 'release.json'
    script:
    """
    export PYTHONNOUSERSITE=1
    unset PYTHONPATH PYTHONHOME
    python3 '${params.manager}' --db-root '${params.db_root}' --db-version '${params.db_version}' finalize > release.json
    """
}

workflow {
    [params.db_root, params.manager, params.builder, params.profile_sif, params.report_dir].each { p ->
        if (!(p instanceof String) || !(p ==~ /\/[A-Za-z0-9_.\/-]+/)) {
            error 'Reference preparation requires safe absolute paths'
        }
    }
    if (params.db_version != 'v1') { error 'Only reference v1 is supported' }
    // Release manager holds an exclusive lock for each construction. Submit
    // only one task at a time (config); independent acquisition used two.
    BUILD_REFERENCE_COMPONENT(Channel.of('metaphlan', 'chocophlan', 'uniref90', 'utility_mapping', 'host'))
    SEAL_REFERENCE_RELEASE(BUILD_REFERENCE_COMPONENT.out.collect())
}
