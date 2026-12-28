import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { SCORE_SUFFIXES } from 'bapu-player/song'

test('“打开方式”里的扩展名和播放器能读的一样', () => {
  const script = readFileSync(new URL('build/installer.nsh', import.meta.url), 'utf8')
  const offered = [...script.matchAll(/\$\{ACTION\} "(\.\w+)"/g)].map(m => m[1])
  assert.deepEqual(offered.sort(), [...SCORE_SUFFIXES].sort())
})
