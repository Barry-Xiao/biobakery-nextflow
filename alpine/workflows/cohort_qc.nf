nextflow.enable.dsl=2
params.run_dir = null
params.script = null
params.outdir = null
process PREPROCESS_REPORT {
    cache false
    publishDir params.outdir, mode: 'copy', overwrite: false
    output:
    path 'summary'
    script:
    """
    umask 077
    export HOME="\$PWD"
    /opt/qc/bin/verify-qc
    /opt/qc/bin/python -s '${params.script}' qc --run '${params.run_dir}'
    """
}
workflow {
    [params.run_dir, params.script, params.outdir].each { p ->
        if (!(p instanceof String) || !(p ==~ /\/[A-Za-z0-9_.\/-]+/)) error 'Unsafe cohort QC path'
    }
    PREPROCESS_REPORT()
}
