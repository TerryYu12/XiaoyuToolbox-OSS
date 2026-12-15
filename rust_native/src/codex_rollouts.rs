use std::fs::File;
use std::io::{BufRead, BufReader};

use chrono::{DateTime, FixedOffset, Local, NaiveDate, NaiveDateTime, TimeZone};
use memchr::memmem::Finder;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};
use rayon::prelude::*;
use serde::Deserialize;
use serde_json::Value;

type CodexFileRow = (f64, i64, i64, i64, i64, i64);
type CodexModelRow = (f64, String, i64, i64, i64, i64, i64);
type CodexEventRow = (f64, i64, i64, i64, i64, String);
type CodexParsed = (Option<CodexFileRow>, Vec<CodexModelRow>, Vec<CodexEventRow>);

const UNKNOWN_MODEL: &str = "未识别模型";

#[derive(Deserialize)]
struct TurnContextPayload {
    #[serde(default)]
    model: Option<Value>,
}

#[derive(Deserialize)]
struct TurnContextEntry {
    #[serde(rename = "type", default)]
    kind: Option<Value>,
    #[serde(default)]
    payload: Option<TurnContextPayload>,
}

#[derive(Deserialize)]
struct UsageFields {
    #[serde(default)]
    input_tokens: Option<Value>,
    #[serde(default)]
    cached_input_tokens: Option<Value>,
    #[serde(default)]
    cache_write_input_tokens: Option<Value>,
    #[serde(default)]
    output_tokens: Option<Value>,
}

#[derive(Deserialize)]
struct TokenInfo {
    #[serde(default)]
    last_token_usage: Option<UsageFields>,
    #[serde(default)]
    total_token_usage: Option<Value>,
}

#[derive(Deserialize)]
struct TokenCountPayload {
    #[serde(default)]
    info: Option<TokenInfo>,
}

#[derive(Deserialize)]
struct TokenCountEntry {
    #[serde(default)]
    timestamp: Option<Value>,
    #[serde(default)]
    payload: Option<TokenCountPayload>,
}

fn val_to_i64(v: Option<&Value>) -> i64 {
    match v {
        Some(Value::Number(n)) => {
            if let Some(i) = n.as_i64() {
                i
            } else if let Some(u) = n.as_u64() {
                u as i64
            } else if let Some(f) = n.as_f64() {
                f as i64
            } else {
                0
            }
        }
        Some(Value::Bool(b)) => i64::from(*b),
        _ => 0,
    }
}

fn val_truthy_string(v: Option<&Value>) -> Option<String> {
    match v {
        None | Some(Value::Null) => None,
        Some(Value::Bool(false)) => None,
        Some(Value::Bool(true)) => Some("True".to_string()),
        Some(Value::String(s)) => {
            if s.is_empty() {
                None
            } else {
                Some(s.clone())
            }
        }
        Some(Value::Number(n)) => {
            if n.as_i64() == Some(0) || n.as_f64() == Some(0.0) {
                None
            } else {
                Some(n.to_string())
            }
        }
        Some(Value::Array(a)) => {
            if a.is_empty() {
                None
            } else {
                Some(Value::Array(a.clone()).to_string())
            }
        }
        Some(Value::Object(m)) => {
            if m.is_empty() {
                None
            } else {
                Some(Value::Object(m.clone()).to_string())
            }
        }
    }
}

fn dt_to_epoch_f64<Tz: TimeZone>(dt: DateTime<Tz>) -> f64 {
    let secs = dt.timestamp();
    let micros = dt.timestamp_subsec_micros() as i64;
    if micros == 0 {
        secs as f64
    } else {
        (secs as f64) + (micros as f64) / 1_000_000.0
    }
}

fn parse_iso_ts_f64(raw: &str) -> Option<f64> {
    let s = raw.trim();
    if s.is_empty() {
        return None;
    }
    if let Ok(dt) = DateTime::parse_from_rfc3339(s) {
        return Some(dt_to_epoch_f64(dt));
    }

    let mut norm = String::with_capacity(s.len() + 6);
    if s.ends_with('z') || s.ends_with('Z') {
        norm.push_str(&s[..s.len() - 1]);
        norm.push_str("+00:00");
    } else {
        norm.push_str(s);
    }
    if norm.len() > 10 && norm.as_bytes()[10] == b' ' {
        // SAFETY: index 10 was verified as ASCII space 0x20.
        unsafe {
            norm.as_bytes_mut()[10] = b'T';
        }
    }

    if let Ok(dt) = DateTime::parse_from_rfc3339(&norm) {
        return Some(dt_to_epoch_f64(dt));
    }

    for fmt in [
        "%Y-%m-%dT%H:%M:%S%.f%z",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M%z",
        "%Y-%m-%dT%H:%M:%S%.f%:z",
        "%Y-%m-%dT%H:%M:%S%:z",
    ] {
        if let Ok(dt) = DateTime::<FixedOffset>::parse_from_str(&norm, fmt) {
            return Some(dt_to_epoch_f64(dt));
        }
    }

    for fmt in [
        "%Y-%m-%dT%H:%M:%S%.f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
    ] {
        if let Ok(ndt) = NaiveDateTime::parse_from_str(&norm, fmt) {
            if let Some(dt) = Local.from_local_datetime(&ndt).earliest() {
                return Some(dt_to_epoch_f64(dt));
            }
        }
    }

    if let Ok(nd) = NaiveDate::parse_from_str(&norm, "%Y-%m-%d") {
        if let Some(ndt) = nd.and_hms_opt(0, 0, 0) {
            if let Some(dt) = Local.from_local_datetime(&ndt).earliest() {
                return Some(dt_to_epoch_f64(dt));
            }
        }
    }

    None
}

fn timestamp_epoch_val(value: Option<&Value>, depth: u8) -> Option<f64> {
    if depth > 4 {
        return None;
    }
    match value? {
        Value::Object(map) => {
            for key in ["created", "timestamp", "updated", "started", "start"] {
                if let Some(v) = map.get(key) {
                    if !v.is_null() {
                        if let Some(parsed) = timestamp_epoch_val(Some(v), depth + 1) {
                            if parsed != 0.0 {
                                return Some(parsed);
                            }
                        }
                    }
                }
            }
            None
        }
        Value::Number(n) => {
            let mut num = n.as_f64()?;
            if num > 100_000_000_000.0 {
                num /= 1000.0;
            }
            if num > 0.0 {
                Some(num)
            } else {
                None
            }
        }
        Value::Bool(b) => {
            if *b {
                Some(1.0)
            } else {
                None
            }
        }
        Value::String(raw) => {
            let trimmed = raw.trim();
            if trimmed.is_empty() {
                return None;
            }
            if trimmed.starts_with('{') {
                if let Ok(Value::Object(obj)) = serde_json::from_str::<Value>(trimmed) {
                    return timestamp_epoch_val(Some(&Value::Object(obj)), depth + 1);
                }
            }
            if let Ok(mut num) = trimmed.parse::<f64>() {
                if num.is_finite() {
                    if num > 100_000_000_000.0 {
                        num /= 1000.0;
                    }
                    return if num > 0.0 { Some(num) } else { None };
                }
            }
            parse_iso_ts_f64(trimmed)
        }
        _ => None,
    }
}

fn extract_usage_tuple(v: Option<&Value>) -> (i64, i64, i64, i64) {
    let Some(Value::Object(map)) = v else {
        return (0, 0, 0, 0);
    };
    (
        val_to_i64(map.get("input_tokens")),
        val_to_i64(map.get("cached_input_tokens")),
        val_to_i64(map.get("cache_write_input_tokens")),
        val_to_i64(map.get("output_tokens")),
    )
}

fn scan_lines<R: BufRead>(mut reader: R, mtime: f64) -> CodexParsed {
    let turn_ctx_finder = Finder::new(b"\"turn_context\"");
    let last_usage_finder = Finder::new(b"\"last_token_usage\"");
    let total_usage_finder = Finder::new(b"total_token_usage");

    let mut buf = Vec::with_capacity(64 * 1024);
    let mut last_line: Option<Vec<u8>> = None;
    let mut reqs: i64 = 0;
    let mut current_model: Option<String> = None;
    let mut previous_snapshot: Option<(i64, i64, i64, i64)> = None;
    let mut model_usage: Vec<(String, [i64; 5])> = Vec::new();
    let mut events: Vec<CodexEventRow> = Vec::new();

    loop {
        buf.clear();
        let n = match reader.read_until(b'\n', &mut buf) {
            Ok(0) => break,
            Ok(n) => n,
            Err(_) => break,
        };
        let line = &buf[..n];

        if turn_ctx_finder.find(line).is_some() {
            if let Ok(entry) = serde_json::from_slice::<TurnContextEntry>(line) {
                if matches!(entry.kind.as_ref(), Some(Value::String(t)) if t == "turn_context") {
                    if let Some(pl) = entry.payload {
                        if let Some(m) = val_truthy_string(pl.model.as_ref()) {
                            current_model = Some(m);
                        }
                    }
                }
            }
        }

        if last_usage_finder.find(line).is_some() {
            reqs += 1;
            last_line = Some(line.to_vec());
            if let Ok(entry) = serde_json::from_slice::<TokenCountEntry>(line) {
                let info = entry.payload.and_then(|p| p.info);
                let total_val = info.as_ref().and_then(|i| i.total_token_usage.as_ref());
                let snapshot = extract_usage_tuple(total_val);
                let usage = info.as_ref().and_then(|i| i.last_token_usage.as_ref());

                if previous_snapshot != Some(snapshot) {
                    let model_name = current_model
                        .clone()
                        .unwrap_or_else(|| UNKNOWN_MODEL.to_string());
                    let u_in = usage.map_or(0, |u| val_to_i64(u.input_tokens.as_ref()));
                    let u_cached = usage.map_or(0, |u| val_to_i64(u.cached_input_tokens.as_ref()));
                    let u_cw = usage.map_or(0, |u| val_to_i64(u.cache_write_input_tokens.as_ref()));
                    let u_out = usage.map_or(0, |u| val_to_i64(u.output_tokens.as_ref()));

                    if let Some((_, row)) = model_usage.iter_mut().find(|(k, _)| k == &model_name) {
                        row[0] += 1;
                        row[1] += u_in;
                        row[2] += u_cached;
                        row[3] += u_cw;
                        row[4] += u_out;
                    } else {
                        model_usage.push((
                            model_name.clone(),
                            [1, u_in, u_cached, u_cw, u_out],
                        ));
                    }

                    if let Some(ts) = timestamp_epoch_val(entry.timestamp.as_ref(), 0) {
                        if ts != 0.0 {
                            let (e_pure, e_cr) = if u_cached > u_in {
                                (u_in, u_cached)
                            } else {
                                (u_in - u_cached, u_cached)
                            };
                            events.push((ts, e_pure, u_out, e_cr, u_cw, model_name));
                        }
                    }
                }
                previous_snapshot = Some(snapshot);
            }
        } else if last_line.is_none() && total_usage_finder.find(line).is_some() {
            last_line = Some(line.to_vec());
        }

        if buf.capacity() > 1024 * 1024 {
            buf.clear();
            buf.shrink_to(64 * 1024);
        }
    }

    let Some(ref last_bytes) = last_line else {
        return (None, Vec::new(), events);
    };

    let Ok(last_entry) = serde_json::from_slice::<TokenCountEntry>(last_bytes) else {
        return (None, Vec::new(), events);
    };
    let total_val = last_entry
        .payload
        .and_then(|p| p.info)
        .and_then(|i| i.total_token_usage);
    let Some(Value::Object(ref u_map)) = total_val else {
        return (None, Vec::new(), events);
    };
    if u_map.is_empty() {
        return (None, Vec::new(), events);
    }

    let cum_in = val_to_i64(u_map.get("input_tokens"));
    let cum_cached = val_to_i64(u_map.get("cached_input_tokens"));
    let cum_cw = val_to_i64(u_map.get("cache_write_input_tokens"));
    let cum_out = val_to_i64(u_map.get("output_tokens"));
    let row: CodexFileRow = (mtime, reqs, cum_in, cum_cached, cum_cw, cum_out);

    let weights: Vec<i64> = model_usage
        .iter()
        .map(|(_, v)| v[1] + if v[2] > v[1] { v[2] } else { 0 } + v[4])
        .collect();
    let total_w: i64 = weights.iter().sum();

    let mut model_rows: Vec<CodexModelRow> = Vec::new();
    if total_w > 0 {
        for ((name, v), w) in model_usage.iter().zip(weights.iter()) {
            let share = (*w as f64) / (total_w as f64);
            model_rows.push((
                mtime,
                name.clone(),
                v[0],
                ((cum_in as f64) * share).round_ties_even() as i64,
                ((cum_cached as f64) * share).round_ties_even() as i64,
                ((cum_cw as f64) * share).round_ties_even() as i64,
                ((cum_out as f64) * share).round_ties_even() as i64,
            ));
        }
    } else if cum_in != 0 || cum_out != 0 {
        model_rows.push((
            mtime,
            UNKNOWN_MODEL.to_string(),
            reqs,
            cum_in,
            cum_cached,
            cum_cw,
            cum_out,
        ));
    }

    (Some(row), model_rows, events)
}

pub fn parse_codex_file(path: &str, mtime: f64) -> CodexParsed {
    let file = match File::open(path) {
        Ok(f) => f,
        Err(_) => return (None, Vec::new(), Vec::new()),
    };
    if path.ends_with(".zst") {
        let dec = match zstd::stream::read::Decoder::new(file) {
            Ok(d) => d,
            Err(_) => return (None, Vec::new(), Vec::new()),
        };
        let reader = BufReader::with_capacity(256 * 1024, dec);
        scan_lines(reader, mtime)
    } else {
        let reader = BufReader::with_capacity(256 * 1024, file);
        scan_lines(reader, mtime)
    }
}

fn parsed_to_py<'py>(py: Python<'py>, parsed: &CodexParsed) -> PyResult<PyObject> {
    let py_row: PyObject = match parsed.0 {
        Some(r) => PyTuple::new(
            py,
            &[
                r.0.into_pyobject(py)?.into_any(),
                r.1.into_pyobject(py)?.into_any(),
                r.2.into_pyobject(py)?.into_any(),
                r.3.into_pyobject(py)?.into_any(),
                r.4.into_pyobject(py)?.into_any(),
                r.5.into_pyobject(py)?.into_any(),
            ],
        )?
        .into_any()
        .unbind(),
        None => py.None(),
    };

    let model_list = PyList::empty(py);
    for m in &parsed.1 {
        let t = PyTuple::new(
            py,
            &[
                m.0.into_pyobject(py)?.into_any(),
                m.1.as_str().into_pyobject(py)?.into_any(),
                m.2.into_pyobject(py)?.into_any(),
                m.3.into_pyobject(py)?.into_any(),
                m.4.into_pyobject(py)?.into_any(),
                m.5.into_pyobject(py)?.into_any(),
                m.6.into_pyobject(py)?.into_any(),
            ],
        )?;
        model_list.append(t)?;
    }

    let event_list = PyList::empty(py);
    for ev in &parsed.2 {
        let t = PyTuple::new(
            py,
            &[
                ev.0.into_pyobject(py)?.into_any(),
                ev.1.into_pyobject(py)?.into_any(),
                ev.2.into_pyobject(py)?.into_any(),
                ev.3.into_pyobject(py)?.into_any(),
                ev.4.into_pyobject(py)?.into_any(),
                ev.5.as_str().into_pyobject(py)?.into_any(),
            ],
        )?;
        event_list.append(t)?;
    }

    let out = PyTuple::new(
        py,
        &[
            py_row.into_bound(py),
            model_list.into_any(),
            event_list.into_any(),
        ],
    )?;
    Ok(out.into_any().unbind())
}

#[pyfunction]
pub fn parse_codex_rollout_file(py: Python<'_>, path: String, mtime: f64) -> PyResult<PyObject> {
    let parsed = py.allow_threads(|| parse_codex_file(&path, mtime));
    parsed_to_py(py, &parsed)
}

#[pyfunction]
pub fn parse_codex_rollout_batch(
    py: Python<'_>,
    items: Vec<(String, f64)>,
) -> PyResult<Py<PyList>> {
    let results: Vec<CodexParsed> = py.allow_threads(|| {
        let mut work: Vec<(usize, u64)> = items
            .iter()
            .enumerate()
            .map(|(idx, (p, _))| {
                let sz = std::fs::metadata(p).map(|m| m.len()).unwrap_or(0);
                (idx, sz)
            })
            .collect();
        // Schedule largest files first to minimize rayon tail latency.
        work.sort_unstable_by(|a, b| b.1.cmp(&a.1));

        let mut indexed: Vec<(usize, CodexParsed)> = work
            .into_par_iter()
            .map(|(idx, _)| {
                let (ref p, mt) = items[idx];
                (idx, parse_codex_file(p, mt))
            })
            .collect();
        indexed.sort_unstable_by_key(|(idx, _)| *idx);
        indexed.into_iter().map(|(_, res)| res).collect()
    });

    let out = PyList::empty(py);
    for parsed in &results {
        out.append(parsed_to_py(py, parsed)?)?;
    }
    Ok(out.unbind())
}
