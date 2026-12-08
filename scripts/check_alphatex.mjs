// 用前端同版本的 alphaTab 解析 alphaTex，报错时给出行列号。
// 用法：node scripts/check_alphatex.mjs out/<song>/score.alphatex
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'

const require = createRequire(new URL('../web/package.json', import.meta.url))
const alphaTab = require('@coderline/alphatab')
alphaTab.Logger.logLevel = alphaTab.LogLevel.None

const tex = readFileSync(process.argv[2], 'utf8')
try {
  const score = alphaTab.importer.ScoreLoader.loadAlphaTex(tex, new alphaTab.Settings())
  for (const track of score.tracks) {
    const staff = track.staves[0]
    let notes = 0
    for (const bar of staff.bars)
      for (const voice of bar.voices)
        for (const beat of voice.beats) notes += beat.notes.length
    console.log(`ok「${track.name}」：${staff.bars.length} 小节，${notes} 个音，${staff.tuning.length} 弦，显示六线谱=${staff.showTablature}`)
  }
}
catch (e) {
  const items = e?.cause?.diagnostics?.items ?? e?.cause?.items ?? []
  console.error('解析失败：', e.message)
  for (const d of Object.values(e?.cause ?? {}).flatMap(b => b?.items ?? []).slice(0, 10))
    console.error(`  ${d.start?.line}:${d.start?.col} ${d.message}`)
  process.exit(1)
}
