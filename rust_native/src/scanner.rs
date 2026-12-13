use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use pyo3::prelude::*;
use rayon::prelude::*;

#[cfg(windows)]
const FILE_ATTRIBUTE_DIRECTORY: u32 = 0x10;
#[cfg(windows)]
const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;

const PARALLEL_DEPTH_LIMIT: usize = 4;

pub type ScanTreeOut = (
    u64,
    u64,
    u64,
    Vec<String>,
    Vec<String>,
    HashMap<String, u64>,
    HashMap<String, u64>,
    Vec<(String, u64, f64)>,
);

pub type WalkDirFastOut = (u64, u64, u64, f64, Vec<(String, u64, f64)>);

pub type WalkTargetsBatchOut = (
    u64,
    u64,
    u64,
    Vec<String>,
    HashMap<String, u64>,
    HashMap<String, u64>,
    Vec<(String, u64, f64)>,
);

enum EntryKind {
    Dir,
    File(u64, f64),
    Reparse,
    Skip,
}

fn system_time_to_f64(meta: &fs::Metadata) -> f64 {
    match meta.modified() {
        Ok(st) => match st.duration_since(UNIX_EPOCH) {
            Ok(d) => d.as_secs_f64(),
            Err(e) => -(e.duration().as_secs_f64()),
        },
        Err(_) => 0.0,
    }
}

#[cfg(windows)]
fn classify_dir_entry(entry: &fs::DirEntry) -> EntryKind {
    use std::os::windows::fs::MetadataExt;
    // On Windows, DirEntry::metadata() reads cached WIN32_FIND_DATAW without following
    // symlinks/junctions or issuing an extra GetFileAttributesExW call.
    let meta = match entry.metadata() {
        Ok(m) => m,
        Err(_) => return EntryKind::Skip,
    };
    let attrs = meta.file_attributes();
    if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) != 0 {
        return EntryKind::Reparse;
    }
    if (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0 {
        EntryKind::Dir
    } else {
        EntryKind::File(meta.file_size(), system_time_to_f64(&meta))
    }
}

#[cfg(not(windows))]
fn classify_dir_entry(entry: &fs::DirEntry) -> EntryKind {
    let ft = match entry.file_type() {
        Ok(ft) => ft,
        Err(_) => return EntryKind::Skip,
    };
    if ft.is_symlink() {
        return EntryKind::Reparse;
    }
    if ft.is_dir() {
        EntryKind::Dir
    } else if ft.is_file() {
        match entry.metadata() {
            Ok(meta) => EntryKind::File(meta.len(), system_time_to_f64(&meta)),
            Err(_) => EntryKind::Skip,
        }
    } else {
        EntryKind::Skip
    }
}

#[cfg(windows)]
fn is_reparse_path(path: &Path) -> bool {
    use std::os::windows::fs::MetadataExt;
    match fs::symlink_metadata(path) {
        Ok(m) => (m.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT) != 0,
        Err(_) => false,
    }
}

#[cfg(not(windows))]
fn is_reparse_path(path: &Path) -> bool {
    match fs::symlink_metadata(path) {
        Ok(m) => m.file_type().is_symlink(),
        Err(_) => false,
    }
}

#[derive(Default)]
struct ScanAcc {
    nfiles: u64,
    errors: Vec<String>,
    reparse_skipped: Vec<String>,
    own: HashMap<String, u64>,
    files: Vec<(String, u64, f64)>,
}

impl ScanAcc {
    fn merge(&mut self, other: ScanAcc) {
        self.nfiles += other.nfiles;
        self.errors.extend(other.errors);
        self.reparse_skipped.extend(other.reparse_skipped);
        self.own.extend(other.own);
        self.files.extend(other.files);
    }
}

fn scan_subtree_iterative(start_dir: PathBuf, collect_min_size: u64) -> ScanAcc {
    let mut acc = ScanAcc::default();
    let mut stack = vec![start_dir];
    while let Some(dir) = stack.pop() {
        let dir_str = dir.to_string_lossy().into_owned();
        let mut own_size = 0u64;
        match fs::read_dir(&dir) {
            Ok(entries) => {
                for entry_res in entries {
                    let entry = match entry_res {
                        Ok(e) => e,
                        Err(_) => continue,
                    };
                    let p = entry.path();
                    match classify_dir_entry(&entry) {
                        EntryKind::Dir => {
                            stack.push(p);
                        }
                        EntryKind::File(sz, mtime) => {
                            own_size += sz;
                            acc.nfiles += 1;
                            if sz >= collect_min_size {
                                acc.files.push((p.to_string_lossy().into_owned(), sz, mtime));
                            }
                        }
                        EntryKind::Reparse => {
                            acc.reparse_skipped.push(p.to_string_lossy().into_owned());
                        }
                        EntryKind::Skip => {}
                    }
                }
            }
            Err(ex) => {
                acc.errors.push(format!("{dir_str}: {ex}"));
            }
        }
        acc.own.insert(dir_str, own_size);
    }
    acc
}

fn scan_subtree_par(dir: PathBuf, depth: usize, collect_min_size: u64) -> ScanAcc {
    if depth >= PARALLEL_DEPTH_LIMIT {
        return scan_subtree_iterative(dir, collect_min_size);
    }

    let dir_str = dir.to_string_lossy().into_owned();
    let mut own_size = 0u64;
    let mut subdirs = Vec::new();
    let mut acc = ScanAcc::default();

    match fs::read_dir(&dir) {
        Ok(entries) => {
            for entry_res in entries {
                let entry = match entry_res {
                    Ok(e) => e,
                    Err(_) => continue,
                };
                let p = entry.path();
                match classify_dir_entry(&entry) {
                    EntryKind::Dir => subdirs.push(p),
                    EntryKind::File(sz, mtime) => {
                        own_size += sz;
                        acc.nfiles += 1;
                        if sz >= collect_min_size {
                            acc.files.push((p.to_string_lossy().into_owned(), sz, mtime));
                        }
                    }
                    EntryKind::Reparse => {
                        acc.reparse_skipped.push(p.to_string_lossy().into_owned());
                    }
                    EntryKind::Skip => {}
                }
            }
        }
        Err(ex) => {
            acc.errors.push(format!("{dir_str}: {ex}"));
        }
    }
    acc.own.insert(dir_str, own_size);

    if !subdirs.is_empty() {
        let child_acc = subdirs
            .into_par_iter()
            .map(|sub| scan_subtree_par(sub, depth + 1, collect_min_size))
            .reduce(ScanAcc::default, |mut a, b| {
                a.merge(b);
                a
            });
        acc.merge(child_acc);
    }
    acc
}

fn aggregate_bottom_up(own: &HashMap<String, u64>) -> HashMap<String, u64> {
    let mut aggregated = own.clone();
    let mut keys: Vec<(usize, &String)> = own
        .keys()
        .map(|k| (Path::new(k).components().count(), k))
        .collect();
    // Sort deepest paths first so children always roll into parents before parents roll up.
    keys.sort_unstable_by(|a, b| b.0.cmp(&a.0).then_with(|| b.1.cmp(a.1)));

    for (_, d) in keys {
        let child_val = match aggregated.get(d) {
            Some(&v) => v,
            None => continue,
        };
        if let Some(parent) = Path::new(d).parent() {
            let parent_str = parent.to_string_lossy();
            if parent_str != d.as_str() {
                if let Some(pv) = aggregated.get_mut(parent_str.as_ref()) {
                    *pv += child_val;
                }
            }
        }
    }
    aggregated
}

#[derive(Default)]
struct FastWalkAcc {
    total_size: u64,
    files_count: u64,
    dirs_count: u64,
    latest_mtime: f64,
    files: Vec<(String, u64, f64)>,
}

impl FastWalkAcc {
    fn merge(&mut self, other: FastWalkAcc) {
        self.total_size += other.total_size;
        self.files_count += other.files_count;
        self.dirs_count += other.dirs_count;
        if other.latest_mtime > self.latest_mtime {
            self.latest_mtime = other.latest_mtime;
        }
        self.files.extend(other.files);
    }
}

fn fast_walk_iterative(
    start_dir: PathBuf,
    collect_min_size: u64,
    collect_files: bool,
) -> FastWalkAcc {
    let mut acc = FastWalkAcc::default();
    let mut stack = vec![start_dir];
    while let Some(cur) = stack.pop() {
        let entries = match fs::read_dir(&cur) {
            Ok(it) => it,
            Err(_) => continue,
        };
        for entry_res in entries {
            let entry = match entry_res {
                Ok(e) => e,
                Err(_) => continue,
            };
            let p = entry.path();
            match classify_dir_entry(&entry) {
                EntryKind::File(sz, mtime) => {
                    acc.total_size += sz;
                    acc.files_count += 1;
                    if mtime > acc.latest_mtime {
                        acc.latest_mtime = mtime;
                    }
                    if collect_files && sz >= collect_min_size {
                        acc.files.push((p.to_string_lossy().into_owned(), sz, mtime));
                    }
                }
                EntryKind::Dir => {
                    acc.dirs_count += 1;
                    stack.push(p);
                }
                EntryKind::Reparse | EntryKind::Skip => {}
            }
        }
    }
    acc
}

fn fast_walk_par(
    dir: PathBuf,
    depth: usize,
    collect_min_size: u64,
    collect_files: bool,
) -> FastWalkAcc {
    if depth >= PARALLEL_DEPTH_LIMIT {
        return fast_walk_iterative(dir, collect_min_size, collect_files);
    }

    let entries = match fs::read_dir(&dir) {
        Ok(it) => it,
        Err(_) => return FastWalkAcc::default(),
    };
    let mut acc = FastWalkAcc::default();
    let mut subdirs = Vec::new();

    for entry_res in entries {
        let entry = match entry_res {
            Ok(e) => e,
            Err(_) => continue,
        };
        let p = entry.path();
        match classify_dir_entry(&entry) {
            EntryKind::File(sz, mtime) => {
                acc.total_size += sz;
                acc.files_count += 1;
                if mtime > acc.latest_mtime {
                    acc.latest_mtime = mtime;
                }
                if collect_files && sz >= collect_min_size {
                    acc.files.push((p.to_string_lossy().into_owned(), sz, mtime));
                }
            }
            EntryKind::Dir => {
                acc.dirs_count += 1;
                subdirs.push(p);
            }
            EntryKind::Reparse | EntryKind::Skip => {}
        }
    }

    if !subdirs.is_empty() {
        let child_acc = subdirs
            .into_par_iter()
            .map(|sub| fast_walk_par(sub, depth + 1, collect_min_size, collect_files))
            .reduce(FastWalkAcc::default, |mut a, b| {
                a.merge(b);
                a
            });
        acc.merge(child_acc);
    }
    acc
}

struct TargetWalkOut {
    files_count: u64,
    dirs_count: u64,
    errors: Vec<String>,
    own_entries: Vec<(String, u64)>,
    big_files: Vec<(String, u64, f64)>,
}

fn process_single_target(target: String, children_only: bool, collect_min_size: u64) -> TargetWalkOut {
    let mut out = TargetWalkOut {
        files_count: 0,
        dirs_count: 0,
        errors: Vec::new(),
        own_entries: Vec::new(),
        big_files: Vec::new(),
    };
    let tpath = Path::new(&target);

    if let Ok(meta) = fs::metadata(tpath) {
        if meta.is_file() {
            let sz = meta.len();
            let mtime = system_time_to_f64(&meta);
            out.own_entries.push((target.clone(), sz));
            out.files_count += 1;
            if sz >= collect_min_size {
                out.big_files.push((target, sz, mtime));
            }
            return out;
        }
    }

    if !children_only {
        if !is_reparse_path(tpath) {
            let acc = fast_walk_par(PathBuf::from(&target), 0, collect_min_size, true);
            out.own_entries.push((target, acc.total_size));
            out.files_count += acc.files_count;
            out.dirs_count += acc.dirs_count;
            out.big_files.extend(acc.files);
        } else {
            out.own_entries.push((target, 0));
        }
        return out;
    }

    match fs::read_dir(tpath) {
        Ok(entries) => {
            let mut subdirs = Vec::new();
            for entry_res in entries {
                let entry = match entry_res {
                    Ok(e) => e,
                    Err(_) => continue,
                };
                let p = entry.path();
                let p_str = p.to_string_lossy().into_owned();
                match classify_dir_entry(&entry) {
                    EntryKind::File(sz, mtime) => {
                        out.own_entries.push((p_str.clone(), sz));
                        out.files_count += 1;
                        if sz >= collect_min_size {
                            out.big_files.push((p_str, sz, mtime));
                        }
                    }
                    EntryKind::Dir => {
                        subdirs.push((p, p_str));
                    }
                    EntryKind::Reparse | EntryKind::Skip => {}
                }
            }
            if !subdirs.is_empty() {
                let sub_results: Vec<(String, FastWalkAcc)> = subdirs
                    .into_par_iter()
                    .map(|(p, p_str)| {
                        let acc = fast_walk_par(p, 1, 0, false);
                        (p_str, acc)
                    })
                    .collect();
                for (p_str, acc) in sub_results {
                    out.own_entries.push((p_str, acc.total_size));
                    out.files_count += acc.files_count;
                    out.dirs_count += acc.dirs_count + 1;
                }
            }
        }
        Err(ex) => {
            out.errors.push(format!("{target}: {ex}"));
        }
    }

    out
}

// Each job retains at most n paths, including its own directory and merged children.
// Reverse makes the lowest-ranked (size, path) the heap root, matching Python's
// reverse tuple order even when equal-sized files straddle the cutoff.
type TopFiles = BinaryHeap<Reverse<(u64, String)>>;

fn keep_top_file(heap: &mut TopFiles, item: (u64, String), n: usize) {
    if heap.len() < n {
        heap.push(Reverse(item));
    } else if let Some(mut worst) = heap.peek_mut() {
        if item > worst.0 {
            *worst = Reverse(item);
        }
    }
}

fn collect_top_dir(
    dir: &Path,
    heap: &mut TopFiles,
    stack: &mut Vec<PathBuf>,
    n: usize,
    min_size: u64,
) {
    let entries = match fs::read_dir(dir) {
        Ok(it) => it,
        Err(_) => return,
    };
    for entry in entries.flatten() {
        match classify_dir_entry(&entry) {
            EntryKind::Dir => stack.push(entry.path()),
            EntryKind::File(sz, _) if sz >= min_size => {
                // Avoid allocating an owned path for entries below the current cutoff.
                if heap.len() < n || heap.peek().is_some_and(|Reverse((cutoff, _))| sz >= *cutoff) {
                    keep_top_file(heap, (sz, entry.path().to_string_lossy().into_owned()), n);
                }
            }
            _ => {}
        }
    }
}

fn merge_top_files(mut a: TopFiles, mut b: TopFiles, n: usize) -> TopFiles {
    if a.len() < b.len() {
        std::mem::swap(&mut a, &mut b);
    }
    for Reverse(item) in b {
        keep_top_file(&mut a, item, n);
    }
    a
}

fn collect_top_files_par(dir: PathBuf, depth: usize, n: usize, min_size: u64) -> TopFiles {
    let mut heap = TopFiles::new();
    let mut dirs = Vec::new();
    collect_top_dir(&dir, &mut heap, &mut dirs, n, min_size);
    if depth >= PARALLEL_DEPTH_LIMIT {
        while let Some(sub) = dirs.pop() {
            collect_top_dir(&sub, &mut heap, &mut dirs, n, min_size);
        }
        return heap;
    }
    if let Some(children) = dirs
        .into_par_iter()
        .map(|sub| collect_top_files_par(sub, depth + 1, n, min_size))
        .reduce_with(|a, b| merge_top_files(a, b, n))
    {
        heap = merge_top_files(heap, children, n);
    }
    heap
}

#[pyfunction]
pub fn scan_tree(py: Python<'_>, root: String, collect_min_size: u64) -> PyResult<ScanTreeOut> {
    let out = py.allow_threads(|| {
        let root_path = PathBuf::from(&root);
        let acc = scan_subtree_par(root_path, 0, collect_min_size);
        let aggregated = aggregate_bottom_up(&acc.own);
        let total_size = aggregated
            .get(&root)
            .copied()
            .unwrap_or_else(|| acc.own.values().sum());
        let ndirs = acc.own.len() as u64;
        (
            total_size,
            acc.nfiles,
            ndirs,
            acc.errors,
            acc.reparse_skipped,
            acc.own,
            aggregated,
            acc.files,
        )
    });
    Ok(out)
}

#[pyfunction]
pub fn walk_dir_fast(
    py: Python<'_>,
    target: String,
    collect_min_size: u64,
    collect_files: bool,
) -> PyResult<WalkDirFastOut> {
    let out = py.allow_threads(|| {
        let tpath = Path::new(&target);
        if is_reparse_path(tpath) {
            return (0, 0, 0, 0.0, Vec::new());
        }
        let acc = fast_walk_par(PathBuf::from(&target), 0, collect_min_size, collect_files);
        (
            acc.total_size,
            acc.files_count,
            acc.dirs_count,
            acc.latest_mtime,
            acc.files,
        )
    });
    Ok(out)
}

/// Ordered by the original read_dir stream within each kind so equal-size
/// tiles retain the existing stable sort order (directories before files).
pub type TreemapEntries = (Vec<String>, Vec<(String, u64)>, u64, u64, u64, u64);

#[pyfunction]
pub fn treemap_entries(py: Python<'_>, root: String, min_size: i128) -> Option<TreemapEntries> {
    py.allow_threads(|| {
        let mut dirs = Vec::new();
        let mut visible_files = Vec::new();
        let mut total_size = 0u64;
        let mut total_files = 0u64;
        let mut tiny_size = 0u64;
        let mut tiny_files = 0u64;
        for entry in fs::read_dir(root).ok()? {
            let entry = entry.ok()?;
            match classify_dir_entry(&entry) {
                EntryKind::Dir => dirs.push(entry.file_name().into_string().ok()?),
                EntryKind::File(size, _) => {
                    total_size = total_size.checked_add(size)?;
                    total_files += 1;
                    if i128::from(size) >= min_size {
                        visible_files.push((entry.file_name().into_string().ok()?, size));
                    } else {
                        tiny_size += size;
                        tiny_files += 1;
                    }
                }
                // Windows reparse points include more than symlinks and junctions.
                // Let os.scandir preserve its exact classification of those entries.
                #[cfg(windows)]
                EntryKind::Reparse => return None,
                _ => {}
            }
        }
        Some((
            dirs,
            visible_files,
            total_size,
            total_files,
            tiny_size,
            tiny_files,
        ))
    })
}

#[pyfunction]
pub fn walk_dir_stats_batch(py: Python<'_>, targets: Vec<String>) -> Vec<(u64, u64, u64, f64)> {
    py.allow_threads(|| {
        targets
            .into_par_iter()
            .map(|target| {
                let path = PathBuf::from(target);
                if is_reparse_path(&path) {
                    return (0, 0, 0, 0.0);
                }
                let acc = fast_walk_par(path, 0, 0, false);
                (acc.total_size, acc.files_count, acc.dirs_count, acc.latest_mtime)
            })
            .collect()
    })
}

#[pyfunction]
pub fn walk_targets_batch(
    py: Python<'_>,
    targets: Vec<(String, bool)>,
    collect_min_size: u64,
) -> PyResult<WalkTargetsBatchOut> {
    let out = py.allow_threads(|| {
        let per_target: Vec<TargetWalkOut> = targets
            .into_par_iter()
            .map(|(target, children_only)| {
                process_single_target(target, children_only, collect_min_size)
            })
            .collect();

        let mut own: HashMap<String, u64> = HashMap::new();
        let mut files_total = 0u64;
        let mut dirs_total = 0u64;
        let mut errors = Vec::new();
        let mut big_files = Vec::new();

        for item in per_target {
            files_total += item.files_count;
            dirs_total += item.dirs_count;
            errors.extend(item.errors);
            big_files.extend(item.big_files);
            for (k, v) in item.own_entries {
                own.insert(k, v);
            }
        }

        let aggregated = aggregate_bottom_up(&own);
        let total_size = own.values().sum();
        (
            total_size,
            files_total,
            dirs_total,
            errors,
            own,
            aggregated,
            big_files,
        )
    });
    Ok(out)
}

#[pyfunction]
pub fn top_files_scan(
    py: Python<'_>,
    root: String,
    n: usize,
    min_size: u64,
) -> PyResult<Vec<(u64, String)>> {
    let out = py.allow_threads(|| {
        let rpath = PathBuf::from(&root);
        if n == 0 || is_reparse_path(&rpath) {
            return Vec::new();
        }
        collect_top_files_par(rpath, 0, n, min_size)
            .into_sorted_vec()
            .into_iter()
            .map(|Reverse(item)| item)
            .collect()
    });
    Ok(out)
}
