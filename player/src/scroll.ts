/** 自己控制的平滑滚动：时长固定、不过冲，随时能被新的目标或用户的滚轮打断。 */

/** 系统设了减少动态效果 */
export const reduced = matchMedia('(prefers-reduced-motion: reduce)')
const running = new WeakMap<HTMLElement, number>()

/** 最近的能纵向滚动的祖先 */
export function scrollParent(el: HTMLElement): HTMLElement {
  for (let p = el.parentElement; p; p = p.parentElement) {
    const overflow = getComputedStyle(p).overflowY
    if (overflow === 'auto' || overflow === 'scroll') return p
  }
  return document.scrollingElement as HTMLElement
}

export function stopGlide(el: HTMLElement) {
  cancelAnimationFrame(running.get(el) ?? 0)
  running.delete(el)
}

const ease = (p: number) => (p < 0.5 ? 4 * p * p * p : 1 - (-2 * p + 2) ** 3 / 2)

/**
 * 把 el 滚到 top。距离超过两屏时直接跳过去（中间的内容一闪而过，滑了也看不清）；
 * 系统设了减少动态效果时也直接跳。
 */
export function glide(el: HTMLElement, top: number) {
  stopGlide(el)
  const from = el.scrollTop
  const to = Math.max(0, Math.min(top, el.scrollHeight - el.clientHeight))
  const distance = Math.abs(to - from)
  if (distance < 1) return
  if (reduced.matches || distance > el.clientHeight * 2) {
    el.scrollTop = to
    return
  }
  const duration = 320 + Math.min(distance, 600) * 0.3
  const start = performance.now()
  const step = (t: number) => {
    const p = Math.min(1, Math.max(0, (t - start) / duration))
    el.scrollTop = from + (to - from) * ease(p)
    if (p < 1) running.set(el, requestAnimationFrame(step))
    else running.delete(el)
  }
  running.set(el, requestAnimationFrame(step))
}
