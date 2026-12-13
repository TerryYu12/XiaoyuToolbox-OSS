//! Negative prefilter only. Hits still go through Python rule matching,
//! exclusions, validators and the analyzer's protection/permission checks.
use aho_corasick::AhoCorasick;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[pyclass(frozen)]
pub struct DiskFilePrefilter {
    index: AhoCorasick,
}

#[pymethods]
impl DiskFilePrefilter {
    #[new]
    fn new(required_literals: Vec<String>) -> PyResult<Self> {
        let index = AhoCorasick::new(required_literals)
            .map_err(|err| PyValueError::new_err(err.to_string()))?;
        Ok(Self { index })
    }

    /// Positions are stable and include each possible file once.
    fn possible(&self, paths: Vec<String>) -> Vec<usize> {
        paths
            .iter()
            .enumerate()
            .filter_map(|(i, path)| self.index.is_match(path).then_some(i))
            .collect()
    }
}
