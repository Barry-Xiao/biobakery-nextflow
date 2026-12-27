nextflow.enable.dsl=2
params.bind_plan = null
params.probe_script = null
params.report_dir = null
process VERIFY_PILOT_MOUNTS {
    cache false
    publishDir params.report_dir, mode: 'copy', overwrite: false
    input:
    path reads, stageAs: 'input??/*'
    path bind_plan
    output:
    path 'mount-probe.json'
    script:
    def args = (reads instanceof List ? reads : [reads]).collect { "'${it}'" }.join(' ')
    """
    /opt/bb/bin/python -s '${params.probe_script}' '${bind_plan}' ${args}
    """
}
workflow {
    [params.bind_plan,params.probe_script,params.report_dir].each { p ->
        if (!(p instanceof String) || !(p ==~ /\/[A-Za-z0-9_.\/-]+/)) error 'Unsafe probe path'
    }
    def plan = new groovy.json.JsonSlurper().parseText(file(params.bind_plan).text)
    VERIFY_PILOT_MOUNTS(Channel.value(plan.reads.collect { file(it,checkIfExists:true) }), Channel.value(file(params.bind_plan,checkIfExists:true)))
}
