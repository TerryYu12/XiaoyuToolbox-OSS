//! Project only the requested part of ai_models_cache.json. No file access,
//! network, persisted state or re-encoding of scores through a float.
use pyo3::{prelude::*, types::PyBytes};
use serde::{
    de::{self, MapAccess, Visitor},
    Deserialize, Serialize,
};
use serde_json::value::RawValue;
use std::{borrow::Cow, collections::HashMap, fmt};

#[derive(Deserialize)]
struct Cache<'a> {
    #[serde(borrow)]
    sources: Option<HashMap<String, Catalog<'a>>>,
}

// Keep encounter order for Arena's "text or first available" fallback; using a
// Value map here would quietly choose the lexicographically first board.
#[derive(Default)]
struct Boards<'a>(Vec<(String, &'a RawValue)>);

impl<'de: 'a, 'a> Deserialize<'de> for Boards<'a> {
    fn deserialize<D: de::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct Ordered;
        impl<'de> Visitor<'de> for Ordered {
            type Value = Boards<'de>;
            fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str("an Arena board map")
            }
            fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
                let mut boards: Vec<(String, &RawValue)> = Vec::new();
                while let Some(entry) = map.next_entry::<String, &'de RawValue>()? {
                    if boards.iter().any(|(key, _)| key == &entry.0) {
                        return Err(de::Error::custom("duplicate Arena board"));
                    }
                    boards.push(entry);
                }
                Ok(Boards(boards))
            }
        }
        d.deserialize_map(Ordered)
    }
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct Catalog<'a> {
    #[serde(borrow)]
    updated_at: Cow<'a, str>,
    #[serde(borrow)]
    published_at: Cow<'a, str>,
    #[serde(borrow)]
    board: Cow<'a, str>,
    #[serde(borrow)]
    boards: Boards<'a>,
    #[serde(borrow)]
    board_options: Option<&'a RawValue>,
    #[serde(borrow)]
    dimensions: Option<&'a RawValue>,
    #[serde(borrow)]
    models: Vec<&'a RawValue>,
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct Identity<'a> {
    #[serde(borrow)]
    name: Cow<'a, str>,
    #[serde(borrow)]
    org: Cow<'a, str>,
}

#[derive(Serialize)]
struct Page<'a> {
    board: Option<&'a str>,
    updated_at: &'a str,
    source_updated_at: &'a str,
    published_at: &'a str,
    dimensions: Option<&'a RawValue>,
    board_options: Option<&'a RawValue>,
    total: usize,
    items: Vec<&'a RawValue>,
}

fn contains(text: &str, needle: &str) -> Option<bool> {
    // Python normalizes the query. Avoid Unicode database version differences
    // in unusual cased alphabets: hand those queries back to Python.
    if !text.is_ascii()
        && text.chars().any(|c| !c.is_ascii() && !('\u{4e00}'..='\u{9fff}').contains(&c))
    {
        return None;
    }
    Some(text.to_ascii_lowercase().contains(needle))
}

fn project(raw: &[u8], source: &str, board: &str, query: &str, limit: usize) -> Option<Vec<u8>> {
    if !matches!(source, "aa" | "arena" | "livebench" | "vals") || !(1..=5000).contains(&limit) {
        return None;
    }
    let json = std::str::from_utf8(raw).ok()?;
    if !json.trim_start().starts_with('{') {
        return None;
    }
    let cache: Cache = serde_json::from_str(json).ok()?;
    let src: Catalog = match cache.sources {
        Some(mut sources) => sources.remove(source)?,
        None if source == "aa" => serde_json::from_str(json).ok()?,
        _ => return None,
    };
    let chosen;
    let (cat, resolved) = if source == "arena" {
        let boards = &src.boards.0;
        let find = |id: &str| boards.iter().find(|(key, _)| key == id);
        let (key, fragment) = find(board).or_else(|| find("text")).or_else(|| boards.first())?;
        // An empty object has false truthiness in Python and may choose a
        // different fallback board. Decline such malformed cache entries.
        if fragment.get().strip_prefix('{')?.trim_start().starts_with('}') {
            return None;
        }
        chosen = serde_json::from_str::<Catalog>(fragment.get()).ok()?;
        let id = if key == board || chosen.board.is_empty() {
            board
        } else {
            &chosen.board
        };
        (&chosen, Some(id))
    } else {
        (&src, None)
    };
    let mut items = Vec::with_capacity(limit.min(cat.models.len()));
    let mut total = 0;
    for model in &cat.models {
        if !model.get().starts_with('{') {
            return None;
        }
        if !query.is_empty() {
            let item: Identity = serde_json::from_str(model.get()).ok()?;
            if !contains(&item.name, query)? && !contains(&item.org, query)? {
                continue;
            }
        }
        total += 1;
        if items.len() < limit {
            items.push(*model);
        }
    }
    let page = Page {
        board: resolved,
        updated_at: if cat.updated_at.is_empty() {
            &src.updated_at
        } else {
            &cat.updated_at
        },
        source_updated_at: &src.updated_at,
        published_at: if cat.published_at.is_empty() {
            &src.published_at
        } else {
            &cat.published_at
        },
        dimensions: cat.dimensions,
        board_options: src.board_options,
        total,
        items,
    };
    serde_json::to_vec(&page).ok()
}

#[pyfunction]
pub fn model_catalog_page<'py>(
    py: Python<'py>,
    raw: &[u8],
    source: &str,
    board: &str,
    query: &str,
    limit: usize,
) -> Option<Bound<'py, PyBytes>> {
    let page = py.allow_threads(|| project(raw, source, board, query, limit))?;
    Some(PyBytes::new(py, &page))
}
