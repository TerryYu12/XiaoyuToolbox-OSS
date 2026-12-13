//! Enumerate exactly the Python glob depths used by the shared Codex index.
use pyo3::prelude::*;
use std::fs::{self, DirEntry, Metadata};
use std::path::Path;
use std::time::UNIX_EPOCH;

type Rollout = (String, f64, u64);

fn rollout_name(name: &str) -> bool {
    const PREFIX: &[u8] = b"rollout-";
    const SUFFIX: &[u8] = b".jsonl";
    let b = name.as_bytes();
    if b.len() < PREFIX.len() + SUFFIX.len() {
        return false;
    }
    let head = &b[..PREFIX.len()];
    let tail = &b[b.len() - SUFFIX.len()..];
    if cfg!(windows) {
        head.eq_ignore_ascii_case(PREFIX) && tail.eq_ignore_ascii_case(SUFFIX)
    } else {
        head == PREFIX && tail == SUFFIX
    }
}

#[cfg(windows)]
fn followed_metadata(entry: &DirEntry) -> std::io::Result<Metadata> {
    use std::os::windows::fs::MetadataExt;
    let data = entry.metadata()?;
    // Directory enumeration already has size/mtime for ordinary files. A
    // reparse point (including junctions) needs a followed stat, like Python.
    if data.file_attributes() & 0x400 != 0 {
        fs::metadata(entry.path())
    } else {
        Ok(data)
    }
}

#[cfg(not(windows))]
fn followed_metadata(entry: &DirEntry) -> std::io::Result<Metadata> {
    fs::metadata(entry.path())
}

fn collect(dir: &Path, subdirs: u8, rows: &mut Vec<Rollout>) -> Option<()> {
    let Ok(entries) = fs::read_dir(dir) else {
        return Some(());
    };
    // Do not sort: the Python glob and its consumers retain directory order.
    // A non-Unicode filename declines the fast path; Python handles surrogates.
    for next in entries {
        let Ok(entry) = next else { break };
        let name = entry.file_name();
        let name = name.to_str()?;
        if name.starts_with('.') {
            continue;
        }
        if subdirs > 0 {
            let is_dir = match entry.file_type() {
                Ok(t) if t.is_dir() => true,
                Ok(t) if t.is_symlink() => entry.path().is_dir(),
                // Some Windows directory reparse points aren't flagged as
                // symlinks by every runtime; use a followed lookup as needed.
                Ok(t) if t.is_file() && !cfg!(windows) => false,
                _ => entry.path().is_dir(),
            };
            if is_dir {
                collect(&entry.path(), subdirs - 1, rows)?;
            }
        } else if rollout_name(name) {
            let Ok(m) = followed_metadata(&entry) else { continue };
            let modified = m.modified().ok()?;
            let ns = match modified.duration_since(UNIX_EPOCH) {
                Ok(d) => d.as_nanos() as i128,
                Err(e) => -(e.duration().as_nanos() as i128),
            };
            // Python exposes a double built from whole seconds plus the
            // positive fractional component, even for pre-epoch dates.
            let seconds = ns.div_euclid(1_000_000_000) as f64;
            let partial = ns.rem_euclid(1_000_000_000) as f64;
            let path = entry.path();
            rows.push((path.to_str()?.to_owned(), seconds + partial * 1e-9, m.len()));
        }
    }
    Some(())
}

#[pyfunction]
pub fn codex_rollout_entries(
    py: Python<'_>,
    sessions: String,
    archived: String,
) -> Option<Vec<Rollout>> {
    py.allow_threads(|| {
        let mut rows = Vec::new();
        if !sessions.is_empty() {
            collect(Path::new(&sessions), 3, &mut rows)?;
        }
        if !archived.is_empty() {
            collect(Path::new(&archived), 0, &mut rows)?;
        }
        Some(rows)
    })
}
