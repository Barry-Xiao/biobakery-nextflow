nextflow.enable.dsl=2
params.run_dir = null
params.script = null
params.utility_dir = null
params.outdir = null
process FUNCTIONAL_TABLES {
    cache false
    publishDir params.outdir, mode: 'copy', overwrite: false
    output:
    path 'functional_humann_3.9'
    script:
    """
    umask 077
    export HOME="\$PWD"
    /opt/bb/bin/verify-aligners
    /opt/bb/bin/python -s '${params.script}' functional --run '${params.run_dir}' --utility-dir '${params.utility_dir}'
    """
}
workflow {
    [params.run_dir, params.script, params.utility_dir, params.outdir].each { p ->
        if (!(p instanceof String) || !(p ==~ /\/[A-Za-z0-9_.\/-]+/)) error 'Unsafe cohort functional path'
    }
    FUNCTIONAL_TABLES()
}
