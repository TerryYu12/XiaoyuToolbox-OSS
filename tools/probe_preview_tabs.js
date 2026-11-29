// Inspect the raw bytes around every occurrence of the preview-tabs localStorage
// key so we can see how Chromium actually stored it (block layout, compression,
// value length) instead of guessing.
const fs = require('fs')
const path = require('path')

const src = 'C:/Users/11/AppData/Roaming/Hermes/Local Storage/leveldb'
const tmp = path.join(require('os').tmpdir(), 'previewtabs_probe2')
fs.mkdirSync(tmp, { recursive: true })

for (const f of fs.readdirSync(src)) {
  const sfp = path.join(src, f)
  if (!fs.statSync(sfp).isFile()) continue
  try {
    fs.copyFileSync(sfp, path.join(tmp, f))
  } catch {}
}

const key = Buffer.from('hermes.desktop.previewTabs.v2', 'utf8')

for (const f of fs.readdirSync(tmp)) {
  if (!f.endsWith('.ldb') && !f.endsWith('.log') && !f.endsWith('MANIFEST-000001')) continue
  const data = fs.readFileSync(path.join(tmp, f))
  let pos = 0
  while (true) {
    const i = data.indexOf(key, pos)
    if (i < 0) break
    pos = i + 1
    const before = data.slice(Math.max(0, i - 16), i)
    const after = data.slice(i + key.length, i + key.length + 96)
    console.log(`=== ${f} @ ${i}`)
    console.log('  before hex:', before.toString('hex'))
    console.log('  before asc:', JSON.stringify(before.toString('latin1')))
    console.log('  after  hex:', after.toString('hex'))
    console.log('  after  asc:', JSON.stringify(after.toString('latin1').slice(0, 80)))
  }
}
console.log('DONE')
