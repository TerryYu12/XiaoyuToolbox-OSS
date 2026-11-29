// Read the persisted preview tabs from Chromium's Local Storage leveldb without
// taking a lock: copy the files, then parse the block-based table for the
// `hermes.desktop.previewTabs.v2` key and print its value.
const fs = require('fs')
const path = require('path')

const src = 'C:/Users/11/AppData/Roaming/Hermes/Local Storage/leveldb'
const tmp = path.join(require('os').tmpdir(), 'previewtabs_read')
fs.mkdirSync(tmp, { recursive: true })

for (const f of fs.readdirSync(src)) {
  const sfp = path.join(src, f)
  if (!fs.statSync(sfp).isFile()) continue
  try {
    fs.copyFileSync(sfp, path.join(tmp, f))
  } catch (e) {
    // LOCK etc.
  }
}

const key = Buffer.from('hermes.desktop.previewTabs.v2', 'utf8')

function readVarint(buf, i) {
  let s = 0
  let shift = 0
  while (true) {
    const b = buf[i++]
    s |= (b & 0x7f) << shift
    if (!(b & 0x80)) break
    shift += 7
  }
  return [s, i]
}

// Block-based table entry: shared_key_len varint, non_shared_key_len varint,
// value_len varint, shared key bytes, non-shared key bytes, value bytes.
function scanEntryStarts(data) {
  const out = []
  for (let start = 0; start < data.length - 3; start++) {
    let i = start
    let shared, nonshared, vlen
    try {
      ;[shared, i] = readVarint(data, i)
      ;[nonshared, i] = readVarint(data, i)
      ;[vlen, i] = readVarint(data, i)
    } catch {
      continue
    }
    if (shared !== 0) continue
    if (nonshared !== key.length) continue
    if (vlen <= 0 || vlen > 4 * 1024 * 1024) continue
    const k = data.slice(i, i + nonshared)
    if (Buffer.compare(k, key) !== 0) continue
    out.push([start, data.slice(i + nonshared, i + nonshared + vlen)])
  }
  return out
}

// Snappy-compressed blocks: Chromium compresses some blocks. A raw scan finds
// uncompressed ones; fall back to a prefix scan for uncompressed-block hits.
for (const f of fs.readdirSync(tmp)) {
  if (!f.endsWith('.ldb') && !f.endsWith('.log')) continue
  const data = fs.readFileSync(path.join(tmp, f))
  if (data.indexOf(key) < 0) continue
  const hits = scanEntryStarts(data)
  if (!hits.length) continue
  for (const [at, v] of hits) {
    console.log(`=== ${f} entry at ${at} vlen=${v.length}`)
    console.log(v.toString('utf8').slice(0, 4000))
  }
}

console.log('DONE')
