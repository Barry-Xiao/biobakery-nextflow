nextflow.enable.dsl=2
params.db_root = null
params.db_version = 'v1'
params.builder = null
params.report_dir = null
process ACQUIRE_REFERENCE_SOURCE {
    tag "${component}"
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
    python3 '${params.builder}' --db-root '${params.db_root}' --db-version '${params.db_version}' --acquire-component '${component}' > '${component}.json'
    """
}
workflow {
    [params.db_root,params.builder,params.report_dir].each { p ->
        if (!(p instanceof String) || !(p ==~ /\/[A-Za-z0-9_.\/-]+/)) error 'Unsafe acquisition path'
    }
    if (params.db_version != 'v1') error 'Only reference v1 supported'
    ACQUIRE_REFERENCE_SOURCE(Channel.of('host','metaphlan','chocophlan','uniref90','utility_mapping'))
}
