use pyo3::prelude::*;

mod claude_guard;
mod codex_rollouts;
mod disk_prefilter;
mod model_compare;
mod model_rank_view;
mod public_parquet;
mod rollout_index;
mod scanner;

#[pyfunction]
fn version() -> &'static str {
    "0.1.0"
}

#[pymodule]
fn _xy_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add_function(wrap_pyfunction!(claude_guard::parse_claude_native_file_guarded, m)?)?;
    m.add_function(wrap_pyfunction!(codex_rollouts::parse_codex_rollout_file, m)?)?;
    m.add_function(wrap_pyfunction!(codex_rollouts::parse_codex_rollout_batch, m)?)?;
    m.add_class::<disk_prefilter::DiskFilePrefilter>()?;
    m.add_function(wrap_pyfunction!(scanner::scan_tree, m)?)?;
    m.add_function(wrap_pyfunction!(scanner::walk_dir_fast, m)?)?;
    m.add_function(wrap_pyfunction!(scanner::treemap_entries, m)?)?;
    m.add_function(wrap_pyfunction!(scanner::walk_dir_stats_batch, m)?)?;
    m.add_function(wrap_pyfunction!(scanner::walk_targets_batch, m)?)?;
    m.add_function(wrap_pyfunction!(scanner::top_files_scan, m)?)?;
    m.add_function(wrap_pyfunction!(rollout_index::codex_rollout_entries, m)?)?;
    m.add_function(wrap_pyfunction!(model_compare::model_catalog_page, m)?)?;
    m.add_function(wrap_pyfunction!(model_rank_view::rankings_cache_projection, m)?)?;
    m.add_function(wrap_pyfunction!(public_parquet::public_unsnappy, m)?)?;
    m.add_function(wrap_pyfunction!(public_parquet::public_rle_values, m)?)?;
    m.add_function(wrap_pyfunction!(public_parquet::public_plain_values, m)?)?;
    m.add_function(wrap_pyfunction!(public_parquet::public_compact_struct, m)?)?;
    Ok(())
}
