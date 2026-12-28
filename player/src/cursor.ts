import * as alphaTab from '@coderline/alphatab'

/**
 * 播放光标（竖条）。两种谱面（ScoreView、GpView）都不用 alphaTab 的过渡动画：它每拍朝两倍远的地方滑、
 * 到下一拍再纠正，长短音混着时会往回走。这里每帧按正在听到的时间摆，音响起那一刻正好在音符上。
 */

type Handler = alphaTab.ToNextBeatAnimatingCursorHandler
type Lookup = alphaTab.rendering.BoundsLookup
export type MasterBarBounds = alphaTab.rendering.MasterBarBounds
type BeatCursor = Parameters<Handler['placeBeatCursor']>[0]

/** alphaTab 每拍调一次 place / transitionBeatCursor，这里只记下光标元素，再按当前时间摆一次 */
export class TimeCursorHandler extends alphaTab.ToNextBeatAnimatingCursorHandler {
  /** 拿到了（或换了）光标元素：按当前时间摆一次 */
  onBeatCursor?: () => void
  beatCursor: BeatCursor | null = null

  override placeBeatCursor(...[cursor]: Parameters<Handler['placeBeatCursor']>) {
    this.beatCursor = cursor
    this.onBeatCursor?.()
  }

  override transitionBeatCursor(...[cursor]: Parameters<Handler['transitionBeatCursor']>) {
    this.placeBeatCursor(cursor, undefined as never, 0)
  }
}

/** 光标在一小节里经过的点：[小节内的位置, x]，都只增不减 */
export type Path = [at: number, x: number][]

/** 小节里第一个音的 x */
export const firstX = (mb: MasterBarBounds) => mb.bars[0]?.beats[0]?.onNotesX ?? mb.visualBounds.x

/**
 * 小节 mb 里光标经过的点。starts 是每个音的起点和 x，end 是小节的长度（和起点同一种单位）。
 * 最后一个点：接着放的是谱上同一行的下一小节就到它的第一个音，跨小节连续不跳；
 * 行尾小节取小节线再往右、和开头同样远；要跳到别处（反复）就停在小节线上。
 */
export function cursorPath(lookup: Lookup, mb: MasterBarBounds, starts: Iterable<[number, number]>, end: number, next = mb.index + 1): Path {
  const at = new Map<number, number>()
  for (const [pos, x] of starts) if (pos >= 0 && pos < end && !at.has(pos)) at.set(pos, x)
  if (!at.has(0)) at.set(0, firstX(mb))
  const v = mb.visualBounds
  const after = next === mb.index + 1 ? lookup.findMasterBarByIndex(next) : null
  const right = v.x + v.w
  const last = after && after.visualBounds.y === v.y ? firstX(after) : next === mb.index + 1 ? right + (firstX(mb) - v.x) : right
  const path: Path = [...at].sort((p, q) => p[0] - q[0])
  // 装饰音、几个声部的音头可能前后错开一点，不让光标因此往回走
  let x = -Infinity
  for (const point of path) point[1] = x = Math.min(last, Math.max(x, point[1]))
  path.push([end, last])
  return path
}

/** 分段直线：points 的两栏都递增，从 from 那栏的值查另一栏。超出两头的按头尾算 */
export function interpolate(points: [number, number][], value: number, from: 0 | 1 = 0): number {
  if (points.length < 2) return 0
  const to = from ? 0 : 1
  let lo = 0
  let hi = points.length - 1
  while (lo < hi - 1) {
    const mid = (lo + hi) >> 1
    if (points[mid][from] <= value) lo = mid
    else hi = mid
  }
  const [a, b] = [points[lo], points[hi]]
  const part = Math.min(1, Math.max(0, (value - a[from]) / (b[from] - a[from] || 1)))
  return a[to] + part * (b[to] - a[to])
}

export function moveTo(cursor: BeatCursor, mb: MasterBarBounds, x: number) {
  cursor.transitionToX(0, x)
  cursor.setBounds(x, mb.visualBounds.y, 1, mb.visualBounds.h)
}

/**
 * 合成器放到了曲子的第几秒。alphaTab 大约 0.1 秒报一次位置，报的是刚交给声卡的那一块的末尾，
 * 真正听到要晚两块（ScriptProcessor 是双缓冲）再加声卡的延迟。报的时刻有早有晚，最早的那次最准。
 */
export class SynthClock {
  /** 4096 是 alphaTab 的缓冲区大小 */
  private static readonly BLOCK = 4096
  /** 最近几次报的位置换算出的起点（performance.now 的秒数减去位置） */
  private origins: number[] = []
  private latest = 0

  reset() {
    this.origins = []
  }

  /** 报来的位置（曲子的秒数）和播放倍数 */
  report(time: number, rate: number) {
    this.latest = time
    this.origins.push(performance.now() / 1000 - time / rate)
    if (this.origins.length > 16) this.origins.shift()
  }

  /** 现在听到第几秒；还没报过位置时是 null */
  heard(rate: number, ctx: AudioContext | null | undefined): number | null {
    if (!this.origins.length) return null
    const delay = (2 * SynthClock.BLOCK) / (ctx?.sampleRate ?? 44100) + (ctx?.outputLatency || 0)
    const time = (performance.now() / 1000 - Math.min(...this.origins) - delay) * rate
    return Math.min(time, this.latest)
  }
}
