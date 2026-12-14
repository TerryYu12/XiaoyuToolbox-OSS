//! Opt-in strict projection for ordinary Claude usage rows.
//! None requests an exact replay by the caller's existing Python loader.
use chrono::DateTime;
use memchr::{memchr2_iter, memmem::Finder};
use pyo3::prelude::*;
use pyo3::intern;
use pyo3::types::{PyDict, PyList};
use serde::de::{value::MapAccessDeserializer, MapAccess, Visitor};
use serde::{Deserialize, Deserializer};
use std::fmt;
use std::fs::File;
use std::io::{BufRead, BufReader, Read};
use std::marker::PhantomData;

struct ClaudeRow {
    ts: i64,
    id: String,
    model: String,
    input: i64,
    output: i64,
    cache_read: i64,
    cache_creation: i64,
    session: String,
    entrypoint: String,
    cc_haha: bool,
}

fn rows_to_pylist<'py>(py: Python<'py>, rows: &[ClaudeRow]) -> PyResult<Bound<'py, PyList>> {
    let k_ts = intern!(py, "ts");
    let k_id = intern!(py, "id");
    let k_model = intern!(py, "model");
    let k_input = intern!(py, "input");
    let k_output = intern!(py, "output");
    let k_cr = intern!(py, "cache_read");
    let k_cc = intern!(py, "cache_creation");
    let k_session = intern!(py, "session");
    let k_entry = intern!(py, "entrypoint");
    let k_cchaha = intern!(py, "cc_haha");

    let list = PyList::empty(py);
    for r in rows {
        let dict = PyDict::new(py);
        dict.set_item(k_ts, r.ts)?;
        dict.set_item(k_id, &r.id)?;
        dict.set_item(k_model, &r.model)?;
        dict.set_item(k_input, r.input)?;
        dict.set_item(k_output, r.output)?;
        dict.set_item(k_cr, r.cache_read)?;
        dict.set_item(k_cc, r.cache_creation)?;
        dict.set_item(k_session, &r.session)?;
        dict.set_item(k_entry, &r.entrypoint)?;
        dict.set_item(k_cchaha, r.cc_haha)?;
        list.append(dict)?;
    }
    Ok(list)
}

const MAX_RECORD_BYTES: usize = 2 * 1024 * 1024;

/// Derived Serde structs also accept positional JSON arrays. The audited
/// Python adapter requires dicts for the objects whose fields it consumes.
struct Object<T>(T);

impl<'de, T: Deserialize<'de>> Deserialize<'de> for Object<T> {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct OnlyMap<T>(PhantomData<T>);
        impl<'de, T: Deserialize<'de>> Visitor<'de> for OnlyMap<T> {
            type Value = Object<T>;
            fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str("a JSON object")
            }
            fn visit_map<M: MapAccess<'de>>(self, m: M) -> Result<Self::Value, M::Error> {
                T::deserialize(MapAccessDeserializer::new(m)).map(Object)
            }
        }
        d.deserialize_map(OnlyMap(PhantomData))
    }
}

#[derive(Deserialize)]
struct Usage {
    input_tokens: Option<i64>,
    output_tokens: Option<i64>,
    cache_read_input_tokens: Option<i64>,
    cache_creation_input_tokens: Option<i64>,
}

#[derive(Deserialize)]
struct Message {
    id: Option<String>,
    model: Option<String>,
    usage: Option<Object<Usage>>,
}

#[derive(Deserialize)]
struct Record {
    #[serde(rename = "type")]
    kind: Option<String>,
    message: Option<Object<Message>>,
    timestamp: Option<String>,
    uuid: Option<String>,
    #[serde(rename = "sessionId")]
    session: Option<String>,
    entrypoint: Option<String>,
    version: Option<String>,
}

fn nonempty(v: Option<String>) -> Option<String> {
    v.filter(|s| !s.is_empty())
}

/// Only explicit-offset ISO timestamps in the ordinary log range, with at most
/// Python's six fractional digits. This avoids platform-local/DST ambiguity,
/// chrono leap seconds, negative-epoch floor/truncation, and float rollovers.
fn canonical_timestamp(s: &str) -> Option<i64> {
    let b = s.as_bytes();
    if b.len() < 20 || b[4] != b'-' || b[7] != b'-' || b[10] != b'T'
        || b[13] != b':' || b[16] != b':'
        || ![0..4, 5..7, 8..10, 11..13, 14..16, 17..19]
            .iter()
            .all(|r| b[r.clone()].iter().all(u8::is_ascii_digit))
        || b[17] > b'5'
        || &b[..4] < &b"1970"[..] || &b[..4] > &b"2099"[..]
    {
        return None;
    }
    let mut pos = 19;
    if b[pos] == b'.' {
        pos += 1;
        let digits = b[pos..].iter().take_while(|c| c.is_ascii_digit()).count();
        if !(1..=6).contains(&digits) {
            return None;
        }
        pos += digits;
    }
    let tz = &b[pos..];
    if tz != b"Z"
        && !(tz.len() == 6
            && matches!(tz[0], b'+' | b'-')
            && tz[3] == b':'
            && tz[1..3].iter().all(u8::is_ascii_digit)
            && tz[4..6].iter().all(u8::is_ascii_digit)
            && tz[4] <= b'5')
    {
        return None;
    }
    let t = DateTime::parse_from_rfc3339(s).ok()?.timestamp();
    (t >= 0).then_some(t)
}

fn parse_checked(path: &str) -> Option<Vec<ClaudeRow>> {
    let mut reader = BufReader::with_capacity(256 * 1024, File::open(path).ok()?);
    let mut line = Vec::with_capacity(16 * 1024);
    let mut rows = Vec::new();
    let usage = Finder::new(b"\"usage\"");
    let assistant = Finder::new(b"\"assistant\"");
    loop {
        line.clear();
        let got = reader
            .by_ref()
            .take(MAX_RECORD_BYTES as u64 + 1)
            .read_until(b'\n', &mut line)
            .ok()?;
        if got == 0 {
            break;
        }
        if got > MAX_RECORD_BYTES {
            return None;
        }
        // This is the same per-line byte filter in the audited Python adapter.
        if usage.find(&line).is_none() || assistant.find(&line).is_none() {
            continue;
        }
        // Do not skip malformed/overly deep fields or integers CPython can
        // reject under its decimal digit limit, even in otherwise unused keys.
        if std::str::from_utf8(&line).is_err()
            || memchr2_iter(b'[', b'{', &line).nth(128).is_some()
            || (line.len() >= 640
                && line.chunks_exact(256).any(|chunk| chunk.iter().all(u8::is_ascii_digit)))
        {
            return None;
        }
        let Object(record): Object<Record> = serde_json::from_slice(&line).ok()?;
        if record.kind.as_deref() != Some("assistant") {
            continue;
        }
        let Some(Object(message)) = record.message else {
            continue;
        };
        let Some(Object(usage)) = message.usage else {
            continue;
        };
        let input = usage.input_tokens.unwrap_or(0);
        let output = usage.output_tokens.unwrap_or(0);
        let cache_read = usage.cache_read_input_tokens.unwrap_or(0);
        let cache_creation = usage.cache_creation_input_tokens.unwrap_or(0);
        if [input, output, cache_read, cache_creation] == [0; 4] {
            continue;
        }
        let ts = canonical_timestamp(&nonempty(record.timestamp)?)?;
        let id = nonempty(message.id)
            .or(nonempty(record.uuid))
            .unwrap_or_default();
        let model = nonempty(message.model).unwrap_or_default();
        let session = nonempty(record.session).unwrap_or_default();
        let entrypoint = nonempty(record.entrypoint).unwrap_or_else(|| "sdk-cli".to_string());
        let cc_haha = record.version.as_deref() == Some("999.0.0-local");
        rows.push(ClaudeRow { ts, id, model, input, output, cache_read, cache_creation, session, entrypoint, cc_haha });
    }
    Some(rows)
}

#[pyfunction]
pub fn parse_claude_native_file_guarded(py: Python<'_>, path: String) -> PyResult<Option<Py<PyList>>> {
    let Some(rows) = py.allow_threads(|| parse_checked(&path)) else {
        return Ok(None);
    };
    Ok(Some(rows_to_pylist(py, &rows)?.unbind()))
}
