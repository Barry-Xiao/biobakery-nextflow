nextflow.enable.dsl=2
params.sheet = null
params.script_dir = null
params.profile = null
params.outdir = null
params.handoff_root = null
params.sample_only = false
params.host_index = '/db/host/combined_bowtie2/data/human_combined'

process PREPROCESS_SAMPLE {
    tag "$sample"
    cache false
    publishDir "${params.outdir}/preprocessing/per_sample", mode: 'copy', overwrite: false
    input:
    tuple val(sample), val(read1), val(read2)
    output:
    path "${sample}"
    script:
    def mate = read2 ? "--read2 '${read2}'" : ''
    def handoff = params.handoff_root ? "/opt/qc/bin/python -s '${params.script_dir}/profile_handoff.py' stage --folder '${sample}' --root '${params.handoff_root}' --sample '${sample}' ${read2 ? '--paired' : ''}" : ''
    """
    umask 077
    export HOME="\$PWD"
    /opt/qc/bin/verify-qc
    /opt/qc/bin/python -s '${params.script_dir}/preprocess_reads.py' --sample '${sample}' \
        --read1 '${read1}' ${mate} --index '${params.host_index}' --profile '${params.profile}' \
        --threads ${task.cpus} --output '${sample}'
    ${handoff}
    """
}

process PREPROCESS_REPORT {
    cache false
    publishDir "${params.outdir}/preprocessing", mode: 'copy', overwrite: false
    input:
    path samples
    output:
    path 'summary'
    script:
    def dirs = (samples instanceof List ? samples : [samples]).collect { "'${it}'" }.join(' ')
    """
    umask 077
    export HOME="\$PWD"
    /opt/qc/bin/verify-qc
    /opt/qc/bin/python -s '${params.script_dir}/preprocessing_report.py' \
        --sheet '${params.sheet}' --output summary ${dirs}
    """
}

workflow {
    [params.sheet, params.script_dir, params.profile, params.outdir, params.host_index].each { p ->
        if (!(p instanceof String) || !(p ==~ /\/[A-Za-z0-9_.\/-]+/)) error 'Unsafe preprocessing path'
    }
    if (params.handoff_root && !(params.handoff_root ==~ /\/[A-Za-z0-9_.\/-]+/)) error 'Unsafe handoff path'
    reads = Channel.fromPath(params.sheet, checkIfExists: true).splitCsv(header: true).map { row ->
        def s = row.sample
        def r1 = row.read_1
        def r2 = row.read_2 ?: ''
        if (!(s ==~ /[A-Za-z0-9][A-Za-z0-9_.-]*/) || s in ['summary','reports'] || row.assay != 'mgx' || !(r1 ==~ /\/[A-Za-z0-9_.\/-]+/) || (r2 && !(r2 ==~ /\/[A-Za-z0-9_.\/-]+/))) error 'Invalid preprocessing sample row'
        tuple(s,r1,r2)
    }
    PREPROCESS_SAMPLE(reads)
    if (!params.sample_only) {
        PREPROCESS_REPORT(PREPROCESS_SAMPLE.out.collect())
    }
}
