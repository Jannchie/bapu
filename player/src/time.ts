/** 变速播放可选的倍数 */
const RATES = [0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 1, 1.1, 1.25, 1.5]
export const RATE_OPTIONS = RATES.map(r => ({ value: String(r), label: r === 1 ? '原速' : `${r}×` }))
/** 快（慢）d 档 */
export function nextRate(rate: number, d: number) {
  const i = RATES.indexOf(rate)
  return RATES[Math.max(0, Math.min(RATES.length - 1, (i < 0 ? RATES.indexOf(1) : i) + d))]
}

export function fmtTime(t: number): string {
  const m = Math.floor(t / 60)
  const s = Math.floor(t % 60)
  return `${m}:${String(s).padStart(2, '0')}`
}
