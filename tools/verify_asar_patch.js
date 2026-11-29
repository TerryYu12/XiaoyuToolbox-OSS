// Verify whether the deployed app.asar carries the preview-error patch.
// If the asar copy of dist/ is stale, report exactly which entries differ.
const fs = require('fs')

const asarPath = 'C:/Users/11/AppData/Local/hermes/hermes-agent/apps/desktop/release/win-unpacked/resources/app.asar'
const unpackedDir = 'C:/Users/11/AppData/Local/hermes/hermes-agent/apps/desktop/release/win-unpacked/resources/app.asar.unpacked'

function readAsarHeader(path) {
  const fd = fs.openSync(path, 'r')
  const head = Buffer.alloc(8)
  fs.readSync(fd, head, 0, 8, 0)
  const jsonLen = head.readUInt32LE(4)
  const buf = Buffer.alloc(jsonLen)
  fs.readSync(fd, buf, 0, jsonLen, 8)
  fs.closeSync(fd)
  return JSON.parse(buf.toString('utf8'))
}

function* walk(node, prefix) {
    for (const [name, child] of Object.entries(node.files)) {
      yield* walk(child, prefix + '/' + name)
    }
  } else {
    yield [prefix, node]
  }
}

const header = readAsarHeader(asarPath)
const asarFiles = new Map()
for (const [path, info] of walk(header, '')) {
  if (path.startsWith('/dist/') && !info.unpacked) {
    asarFiles.set(path, info)
  }
}

console.log('packed dist entries in asar:', asarFiles.size)

// Check the patch marker inside asar
const target = [...asarFiles.keys()].filter(p => p.startsWith('/dist/assets/') && p.includes('index-'))
console.log('index chunks in asar:', target)

for (const p of target) {
  const info = asarFiles.get(p)
  const fd = fs.openSync(asarPath, 'r')
  const buf = Buffer.alloc(info.size)
  // data starts at 8 + jsonLen padded to 4 + offset
  const jsonLen = Buffer.alloc(8)
  fs.readSync(fd, jsonLen, 0, 8, 0)
  const jlen = jsonLen.readUInt32LE(4)
  const dataStart = 8 + jlen + (4 - (jlen % 4)) % 4
  fs.readSync(fd, buf, 0, info.size, dataStart + Number(info.offset))
  fs.closeSync(fd)
  const has = buf.includes('closeThisTab') || buf.includes('关闭此标签页')
  console.log(`${p}: size=${info.size} patchPresent=${has}`)
}

// Compare with unpacked (patched) copies
for (const p of [...asarFiles.keys()].filter(p => p.startsWith('/dist/assets/') && p.includes('preview'))) {
  const info = asarFiles.get(p)
  const local = unpackedDir + p
  if (!fs.existsSync(local)) {
    console.log(`${p}: MISSING in unpacked`)
    continue
  }
  const localSize = fs.statSync(local).size
  console.log(`${p}: asar=${info.size} unpacked=${localSize} ${info.size === localSize ? 'SAME' : 'DIFFER'}`)
}
