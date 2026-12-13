//! Wire-compatible projection of the ranking cache. Python still resolves
//! aliases, snapshots and source labels. Nonselected row payloads stay raw.
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use serde::{de::{MapAccess, Visitor}, Deserialize, Deserializer};
use serde_json::value::RawValue;
use std::{collections::HashSet, fmt};

struct Boards<'a>(Vec<(String, &'a RawValue)>);
impl<'de> Deserialize<'de> for Boards<'de> {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct Ordered;
        impl<'de> Visitor<'de> for Ordered {
            type Value = Boards<'de>;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("an ordered map of ranking boards")
            }
            fn visit_map<M: MapAccess<'de>>(self, mut m: M) -> Result<Self::Value, M::Error> {
                let mut out = Vec::new();
                let mut seen = HashSet::new();
                while let Some((k, v)) = m.next_entry::<String, &'de RawValue>()? {
                    if !seen.insert(k.clone()) {
                        return Err(serde::de::Error::custom("duplicate board key"));
                    }
                    out.push((k, v));
                }
                Ok(Boards(out))
            }
        }
        d.deserialize_map(Ordered)
    }
}

#[derive(Deserialize)]
struct Envelope<'a> {
    #[serde(borrow)]
    rankings: Option<&'a RawValue>,
}

#[derive(Deserialize)]
struct BoardLabel<'a> {
    #[serde(borrow)]
    name: Option<&'a RawValue>,
    #[serde(borrow)]
    subnav_name: Option<&'a RawValue>,
}

fn object(s: &[u8]) -> bool {
    s.iter().copied().find(|b| !matches!(b, b' ' | b'\r' | b'\n' | b'\t')) == Some(b'{')
}

fn project(raw: &[u8], wanted: &[String]) -> Option<Vec<u8>> {
    if !object(raw) || std::str::from_utf8(raw).is_err() {
        return None;
    }
    let wire: Envelope<'_> = serde_json::from_slice(raw).ok()?;
    let boards: Boards<'_> = serde_json::from_str(wire.rankings?.get()).ok()?;
    let mut out = Vec::new();
    out.push(b'{');
    for (i, (key, payload)) in boards.0.into_iter().enumerate() {
        if i != 0 { out.push(b','); }
        serde_json::to_writer(&mut out, &key).ok()?;
        out.push(b':');
        if !object(payload.get().as_bytes()) {
            return None;
        }
        if wanted.iter().any(|x| x == &key) {
            out.extend_from_slice(payload.get().as_bytes());
        } else if key.starts_with("arena__") || key.starts_with("livebench__") {
            let labels: BoardLabel<'_> = serde_json::from_str(payload.get()).ok()?;
            out.extend_from_slice(b"{\"name\":");
            out.extend_from_slice(labels.name.map_or("null", RawValue::get).as_bytes());
            out.extend_from_slice(b",\"subnav_name\":");
            out.extend_from_slice(labels.subnav_name.map_or("null", RawValue::get).as_bytes());
            out.push(b'}');
        } else {
            out.extend_from_slice(b"{}");
        }
    }
    out.push(b'}');
    Some(out)
}

#[pyfunction]
pub fn rankings_cache_projection(py: Python<'_>, raw: &[u8], wanted: Vec<String>) -> Option<Py<PyBytes>> {
    let result = py.allow_threads(|| project(raw, &wanted))?;
    Some(PyBytes::new(py, &result).unbind())
}
