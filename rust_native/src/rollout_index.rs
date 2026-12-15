//! Enumerate exactly the Python glob depths used by the shared Codex index.
use pyo3::prelude::*;
use std::collections::HashSet;
use std::fs::{self, DirEntry, Metadata};
use std::path::Path;
use std::time::UNIX_EPOCH;

type Rollout = (String, f64, u64);

fn match_rollout(name: &str, include_zst: bool) -> Option<bool> {
    const PREFIX: &[u8] = b"rollout-";
    const PLAIN_SUFFIX: &[u8] = b".jsonl";
    const ZST_SUFFIX: &[u8] = b".jsonl.zst";
    let b = name.as_bytes();
    if b.len() < PREFIX.len() + PLAIN_SUFFIX.len() {
        return None;
    }
    let head = &b[..PREFIX.len()];
    let head_ok = if cfg!(windows) {
        head.eq_ignore_ascii_case(PREFIX)
    } else {
        head == PREFIX
    };
    if !head_ok {
        return None;
    }
    let plain_tail = &b[b.len() - PLAIN_SUFFIX.len()..];
    let is_plain = if cfg!(windows) {
        plain_tail.eq_ignore_ascii_case(PLAIN_SUFFIX)
    } else {
        plain_tail == PLAIN_SUFFIX
    };
    if is_plain {
        return Some(false);
    }
    if include_zst && b.len() >= PREFIX.len() + ZST_SUFFIX.len() {
        let zst_tail = &b[b.len() - ZST_SUFFIX.len()..];
        let is_zst = if cfg!(windows) {
            zst_tail.eq_ignore_ascii_case(ZST_SUFFIX)
        } else {
            zst_tail == ZST_SUFFIX
        };
        if is_zst {
            return Some(true);
        }
    }
    None
}

fn stem_key(path: &str, suffix_len: usize) -> String {
    let base = &path[..path.len() - suffix_len];
    if cfg!(windows) {
        base.to_lowercase()
    } else {
        base.to_owned()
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

fn collect(
    dir: &Path,
    subdirs: u8,
    include_zst: bool,
    plain_rows: &mut Vec<Rollout>,
    zst_rows: &mut Vec<Rollout>,
) -> Option<()> {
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
                collect(&entry.path(), subdirs - 1, include_zst, plain_rows, zst_rows)?;
            }
        } else if let Some(is_zst) = match_rollout(name, include_zst) {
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
            let item = (path.to_str()?.to_owned(), seconds + partial * 1e-9, m.len());
            if is_zst {
                zst_rows.push(item);
            } else {
                plain_rows.push(item);
            }
        }
    }
    Some(())
}

#[pyfunction]
#[pyo3(signature = (sessions, archived, include_zst = false))]
pub fn codex_rollout_entries(
    py: Python<'_>,
    sessions: String,
    archived: String,
    include_zst: bool,
) -> Option<Vec<Rollout>> {
    py.allow_threads(|| {
        let mut plain_rows = Vec::new();
        let mut zst_rows = Vec::new();
        if !sessions.is_empty() {
            collect(Path::new(&sessions), 3, include_zst, &mut plain_rows, &mut zst_rows)?;
        }
        if !archived.is_empty() {
            collect(Path::new(&archived), 0, include_zst, &mut plain_rows, &mut zst_rows)?;
        }
        if include_zst && !zst_rows.is_empty() {
            let plain_stems: HashSet<String> = plain_rows
                .iter()
                .map(|(p, _, _)| stem_key(p, 6))
                .collect();
            for item in zst_rows {
                if !plain_stems.contains(&stem_key(&item.0, 10)) {
                    plain_rows.push(item);
                }
            }
        }
        Some(plain_rows)
    })
}
