# Shared reference-only phases. Caller supplies verified here, run, settings and action.
manager() { python3 -s "$here/bin/database_manager.py" --db-root "$DB_ROOT" --db-version "$DB_VERSION" "$@"; }
phase() {
    local name=$1; shift
    local base="$run/$name"
    mkdir -p "$base/work" "$base/reports"
    (
        cd "$base"
        export NXF_WORK="$base/work"
        printf '%q ' "$NEXTFLOW_BIN" -log "$base/nextflow.log" "$@" -work-dir "$NXF_WORK" \
            -with-trace "$base/reports/trace.tsv" -with-report "$base/reports/report.html" \
            -with-timeline "$base/reports/timeline.html" -with-dag "$base/reports/dag.html" > "$base/command.txt"
        printf '\n' >> "$base/command.txt"
        "$NEXTFLOW_BIN" -log "$base/nextflow.log" "$@" -work-dir "$NXF_WORK" \
            -with-trace "$base/reports/trace.tsv" -with-report "$base/reports/report.html" \
            -with-timeline "$base/reports/timeline.html" -with-dag "$base/reports/dag.html"
    )
}
prepare_reference() {
    case "$action" in
        reuse) echo 'REFERENCE_REUSE (no acquisition or construction submitted)';;
        prepare|resume_preparation)
            manager initialize > "$run/reference-initialize.json"
            phase acquisition -C "$here/conf/reference-acquire.config" run "$here/workflows/acquire_reference_sources.nf" \
                --db_root "$DB_ROOT" --db_version "$DB_VERSION" --builder "$here/bin/reference_component_builder.py" \
                --report_dir "$run/acquisition/reports"
            phase construction -C "$here/conf/reference-build.config" run "$here/workflows/prepare_reference_databases.nf" \
                --db_root "$DB_ROOT" --db_version "$DB_VERSION" --manager "$here/bin/database_manager.py" \
                --builder "$here/bin/reference_component_builder.py" --profile_sif "$PROFILE_SIF" \
                --report_dir "$run/construction/reports" --require_acquired true;;
        *) fail 'Unrecognized reference route';;
    esac
}
