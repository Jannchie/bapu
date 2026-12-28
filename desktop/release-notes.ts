// 从提交记录写更新说明：node desktop/release-notes.ts v1.2.3
// 只挑动过播放器和桌面应用的 feat、fix、perf，扒谱工具的不写
import { execFileSync } from 'node:child_process'

const git = (...args: string[]) => execFileSync('git', args, { encoding: 'utf8' }).trim()
const tag = process.argv[2]
const KINDS: Record<string, string> = { feat: '新功能', fix: '修复', perf: '更快' }

const previous = git('tag', '--merged', tag, '--sort=-v:refname', '--list', 'v*').split('\n').find(t => t && t !== tag)
const subjects = git('log', '--no-merges', '--format=%s', previous ? `${previous}..${tag}` : tag, '--', 'player', 'desktop').split('\n')

const lines = Object.entries(KINDS).flatMap(([kind, title]) => {
  const items = subjects.flatMap(s => s.match(new RegExp(`^${kind}(?:\\(.+?\\))?!?: (.+)`))?.[1] ?? [])
  return items.length ? [`## ${title}`, '', ...items.map(i => `- ${i}`), ''] : []
})
console.log(lines.length ? lines.join('\n') : '小改动和内部整理。')
