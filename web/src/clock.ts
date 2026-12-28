import { ref } from 'vue'
import { engine } from './engine'

/** 每帧刷新的播放位置（秒），耳朵听到的那一刻 */
export const now = ref(0)

function tick() {
  now.value = engine.heard()
  requestAnimationFrame(tick)
}
requestAnimationFrame(tick)

export function barAt(bars: { time: number }[], t: number): number {
  let lo = 0
  let hi = bars.length - 1
  if (!bars.length || t < bars[0].time) return -1
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1
    if (bars[mid].time <= t) lo = mid
    else hi = mid - 1
  }
  return lo
}

export function fmtTime(t: number): string {
  const m = Math.floor(t / 60)
  const s = Math.floor(t % 60)
  return `${m}:${String(s).padStart(2, '0')}`
}
