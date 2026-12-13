//! Byte kernels used by flat public Hugging Face Parquet boards. No I/O.
use pyo3::{prelude::*, types::PyBytes};

fn take<'a>(src: &mut &'a [u8], n: usize) -> Option<&'a [u8]> {
    let (head, tail) = src.split_at_checked(n)?;
    *src = tail;
    Some(head)
}

fn varint(src: &mut &[u8]) -> Option<usize> {
    let mut n = 0usize;
    for shift in (0..usize::BITS).step_by(7) {
        let b = take(src, 1)?[0];
        let bits = usize::from(b & 127);
        if bits > (usize::MAX >> shift) { return None; }
        n |= bits << shift;
        if b < 128 { return Some(n); }
    }
    None
}

fn little(bytes: &[u8]) -> u64 {
    bytes.iter().enumerate().fold(0, |v, (i, &b)| v | ((b as u64) << (i*8)))
}

fn snappy(mut src: &[u8]) -> Option<Vec<u8>> {
    let max = varint(&mut src)?;
    // Do not reserve an untrusted length up front. Larger valid pages can
    // still use the legacy implementation.
    if max > 64 * 1024 * 1024 { return None; }
    let mut out = Vec::<u8>::with_capacity(max.min(64 * 1024));
    while !src.is_empty() {
        let tag = take(&mut src, 1)?[0] as usize;
        let ty = tag & 3;
        if ty == 0 {
            let n = tag >> 2;
            let n = if n < 60 { n + 1 } else {
                usize::try_from(little(take(&mut src, n - 59)?)).ok()?.checked_add(1)?
            };
            if n > max - out.len() { return None; }
            out.extend_from_slice(take(&mut src, n)?);
        } else {
            let (n, offset) = match ty {
                1 => (((tag >> 2) & 7) + 4, ((tag >> 5) << 8) | take(&mut src, 1)?[0] as usize),
                2 => ((tag >> 2) + 1, little(take(&mut src, 2)?) as usize),
                _ => ((tag >> 2) + 1, usize::try_from(little(take(&mut src, 4)?)).ok()?),
            };
            if offset == 0 || offset > out.len() || n > max - out.len() { return None; }
            let start = out.len() - offset;
            let mut remaining = n;
            while remaining > 0 {
                let count = remaining.min(out.len() - start);
                out.extend_from_within(start..start + count);
                remaining -= count;
            }
        }
    }
    (out.len() == max).then_some(out)
}

#[pyfunction]
pub fn public_unsnappy<'py>(py: Python<'py>, src: &[u8]) -> Option<Bound<'py, PyBytes>> {
    py.allow_threads(|| snappy(src)).map(|out| PyBytes::new(py, &out))
}

fn hybrid(mut src: &[u8], width: usize, n: usize) -> Option<Vec<u64>> {
    if width == 0 || width > 32 || n > 1_000_000 { return None; }
    let mut out = Vec::with_capacity(n.min(4096));
    let mask = (1_u64 << width) - 1;
    while out.len() < n && !src.is_empty() {
        let hdr = varint(&mut src)?;
        let count = hdr >> 1;
        if hdr & 1 != 0 {
            let chunk = take(&mut src, count.checked_mul(width)?)?;
            let mut bit = 0;
            for _ in 0..count.checked_mul(8)?.min(n - out.len()) {
                let start = bit / 8;
                let shift = bit % 8;
                let nbytes = (shift + width).div_ceil(8);
                out.push((little(&chunk[start..start + nbytes]) >> shift) & mask);
                bit += width;
            }
        } else {
            // The Python RLE path retains high bits even if they exceed width.
            let v = little(take(&mut src, width.div_ceil(8))?);
            out.resize(out.len() + count.min(n - out.len()), v);
        }
    }
    Some(out)
}

#[pyfunction]
pub fn public_rle_values(py: Python<'_>, src: &[u8], width: usize, n: usize) -> Option<Vec<u64>> {
    py.allow_threads(|| hybrid(src, width, n))
}

use pyo3::types::{PyDict, PyList};
use pyo3::IntoPyObjectExt;

enum Plain<'a> {
    Bit(Vec<bool>),
    I32(Vec<i32>),
    I64(Vec<i64>),
    F32(Vec<f32>),
    F64(Vec<f64>),
    Utf8(Vec<&'a str>),
}

// Only read the requested prefix. Page padding and signalling NaN bit patterns
// must not affect row count, sign bits, or Python's promotion of f32 to float.
fn plain(mut src: &[u8], kind: u8, count: usize) -> Option<Plain<'_>> {
    if count > 1_000_000 { return None; }
    macro_rules! numbers {
        ($ty:ty, $variant:ident, $width:expr) => {{
            let bytes = take(&mut src, count.checked_mul($width)?)?;
            let vals = bytes.chunks_exact($width).map(|b| {
                let mut le = [0; $width];
                le.copy_from_slice(b);
                <$ty>::from_le_bytes(le)
            }).collect();
            Plain::$variant(vals)
        }};
    }
    Some(match kind {
        0 => {
            let bytes = take(&mut src, count.div_ceil(8))?;
            Plain::Bit((0..count).map(|i| bytes[i / 8] & (1 << (i % 8)) != 0).collect())
        }
        1 => numbers!(i32, I32, 4),
        2 => numbers!(i64, I64, 8),
        4 => numbers!(f32, F32, 4),
        5 => numbers!(f64, F64, 8),
        6 => {
            let mut vals = Vec::with_capacity(count.min(4096));
            for _ in 0..count {
                let len = little(take(&mut src, 4)?) as usize;
                // Python owns UTF-8 errors="replace" semantics on invalid strings.
                vals.push(std::str::from_utf8(take(&mut src, len)?).ok()?);
            }
            Plain::Utf8(vals)
        }
        _ => return None,
    })
}

#[pyfunction]
pub fn public_plain_values<'py>(
    py: Python<'py>, src: &[u8], kind: u8, count: usize,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let Some(v) = py.allow_threads(|| plain(src, kind, count)) else { return Ok(None); };
    Ok(Some(match v {
        Plain::Bit(a) => a.into_bound_py_any(py)?,
        Plain::I32(a) => a.into_bound_py_any(py)?,
        Plain::I64(a) => a.into_bound_py_any(py)?,
        Plain::F32(a) => a.into_bound_py_any(py)?,
        Plain::F64(a) => a.into_bound_py_any(py)?,
        Plain::Utf8(a) => a.into_bound_py_any(py)?,
    }))
}

// Compact Protocol metadata is tiny compared with the file. Bound recursion
// and combined node count; byte strings borrow directly from the page/metadata.
enum Compact<'a> {
    B(bool), I(i64), F(f64), Bytes(&'a [u8]),
    List(Vec<Compact<'a>>), Map(Vec<(Compact<'a>, Compact<'a>)>),
    Struct(Vec<(i64, Compact<'a>)>),
}

fn zigzag_u(x: usize) -> i64 {
    ((x as u64 >> 1) as i64) ^ -((x & 1) as i64)
}

fn compact_struct<'a>(
    data: &mut &'a [u8], depth: usize, left: &mut usize,
) -> Option<Vec<(i64, Compact<'a>)>> {
    if depth > 48 { return None; }
    let mut fields = Vec::new();
    let mut last = 0_i64;
    loop {
        let header = *take(data, 1)?.first()?;
        if header == 0 { return Some(fields); }
        let delta = header >> 4;
        let field = if delta == 0 {
            zigzag_u(varint(data)?)
        } else { last.checked_add(delta as i64)? };
        last = field;
        fields.push((field, compact_value(data, header & 15, depth + 1, left)?));
    }
}

fn compact_value<'a>(
    data: &mut &'a [u8], kind: u8, depth: usize, left: &mut usize,
) -> Option<Compact<'a>> {
    if depth > 48 || *left == 0 { return None; }
    *left -= 1;
    Some(match kind {
        1 | 2 => Compact::B(kind == 1),
        3 => Compact::I((take(data, 1)?[0] as i8) as i64),
        4..=6 => Compact::I(zigzag_u(varint(data)?)),
        7 => Compact::F(f64::from_le_bytes(take(data, 8)?.try_into().ok()?)),
        8 => {
            let n = varint(data)?;
            Compact::Bytes(take(data, n)?)
        }
        9 | 10 => {
            let header = take(data, 1)?[0];
            let n = match header >> 4 { 15 => varint(data)?, x => x as usize };
            if n > *left { return None; }
            let mut a = Vec::with_capacity(n.min(1024));
            for _ in 0..n { a.push(compact_value(data, header & 15, depth + 1, left)?); }
            Compact::List(a)
        }
        11 => {
            let zero = data.first() == Some(&0);
            let n = varint(data)?;
            if n == 0 && !zero { return None; } // noncanonical map header
            if n > *left / 2 { return None; }
            let mut pairs = Vec::with_capacity(n.min(1024));
            if n > 0 {
                let types = take(data, 1)?[0];
                for _ in 0..n {
                    let k = compact_value(data, types >> 4, depth + 1, left)?;
                    let v = compact_value(data, types & 15, depth + 1, left)?;
                    pairs.push((k,v));
                }
            }
            Compact::Map(pairs)
        }
        12 => Compact::Struct(compact_struct(data, depth + 1, left)?),
        _ => return None,
    })
}

impl Compact<'_> {
    fn into_python(self, py: Python<'_>) -> PyResult<Bound<'_, PyAny>> {
        match self {
            Self::B(v) => v.into_bound_py_any(py),
            Self::I(v) => v.into_bound_py_any(py),
            Self::F(v) => v.into_bound_py_any(py),
            Self::Bytes(v) => Ok(PyBytes::new(py, v).into_any()),
            Self::List(v) => {
                let a = PyList::empty(py);
                for x in v { a.append(x.into_python(py)?)?; }
                Ok(a.into_any())
            }
            Self::Map(v) => {
                let d = PyDict::new(py);
                for (k,x) in v { d.set_item(k.into_python(py)?, x.into_python(py)?)?; }
                Ok(d.into_any())
            }
            Self::Struct(v) => {
                let d = PyDict::new(py);
                for (k,x) in v { d.set_item(k, x.into_python(py)?)?; }
                Ok(d.into_any())
            }
        }
    }
}

#[pyfunction]
pub fn public_compact_struct<'py>(
    py: Python<'py>, src: &[u8], pos: usize,
) -> PyResult<Option<(Bound<'py, PyAny>, usize)>> {
    let v = py.allow_threads(|| {
        let mut data = src.get(pos..)?;
        let mut left = 100_000;
        let fields = compact_struct(&mut data, 0, &mut left)?;
        Some((Compact::Struct(fields), src.len() - data.len()))
    });
    match v {
        Some((fields,end)) => Ok(Some((fields.into_python(py)?, end))),
        None => Ok(None),
    }
}
