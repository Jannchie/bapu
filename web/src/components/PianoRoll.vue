<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { RButton, RPopover, useConfirm } from '@roku-ui/vue'
import type { Analysis, NoteData, Part } from '../api'
import { now } from '../clock'
import { engine } from '../engine'
import { scheme } from 'bapu-player/scheme'

const props = defineProps<{ analysis: Analysis; parts: Part[] }>()
const emit = defineEmits<{
  /** 旋律改了：改后的全部音符，父组件存到后端并重新编排 */
  edit: [part: string, notes: NoteData[]]
  /** 恢复模型结果 */
  reset: [part: string]
}>()

const canvas = ref<HTMLCanvasElement>()
const host = ref<HTMLElement>()
const pxPerSec = ref(90)
const view = ref(0) // 视窗左端时间
const visible = ref<Record<string, boolean>>({})

/** 画的顺序：旋律在最上层，"其他"在最下层 */
const layers = computed(() => {
  const rank = (p: Part) => (p.melody ? 2 : p.id === 'other' ? 0 : 1)
  return [...props.parts].sort((a, b) => rank(a) - rank(b))
})
const shown = (p: Part) => visible.value[p.id] !== false

// 卷帘高度：拖底边调，记在本地
const HEIGHT_KEY = 'bapu.rollHeight'
const MIN_H = 240
const MAX_H = 2000
const height = ref(Math.min(MAX_H, Math.max(MIN_H, Number(localStorage.getItem(HEIGHT_KEY)) || 460)))
watch(height, h => localStorage.setItem(HEIGHT_KEY, String(Math.round(h))))
const KEY_W = 34

const range = computed(() => {
  let lo = Infinity
  let hi = -Infinity
  for (const p of props.parts) {
    if (!shown(p)) continue
    for (const n of p.notes) {
      if (n.pitch < lo) lo = n.pitch
      if (n.pitch > hi) hi = n.pitch
    }
  }
  if (lo > hi) return [48, 84]
  return [Math.max(21, lo - 2), Math.min(108, hi + 2)]
})

const COLORS: Record<string, string> = {}
const partColor = (p: string) => COLORS[`part-${p}`] || COLORS['chart-other']
function readColors() {
  const s = getComputedStyle(document.documentElement)
  const names = ['text', 'text-2', 'text-3', 'line', 'line-2', 'now', 'surface', 'surface-2', 'chart-grid', 'chart-axis', 'chart-other']
  for (const p of props.parts) names.push(`part-${p.id}`)
  for (const k of names) COLORS[k] = s.getPropertyValue(`--${k}`).trim()
  COLORS.fontBody = getComputedStyle(document.body).fontFamily
  COLORS.fontMono = s.getPropertyValue('--font-mono')
}

/** 画布坐标和时间、音高的换算，绘制和鼠标命中共用 */
function geom() {
  const H = height.value
  const [lo, hi] = range.value
  const rowH = H / (hi - lo + 1)
  return {
    lo,
    hi,
    rowH,
    x: (t: number) => KEY_W + (t - view.value) * pxPerSec.value,
    y: (p: number) => H - (p - lo + 1) * rowH,
    time: (px: number) => view.value + (px - KEY_W) / pxPerSec.value,
    pitch: (py: number) => lo + Math.floor((H - py) / rowH),
  }
}

// ---------------------------------------------------------------- 编辑旋律

const MIN_DUR = 0.03 // 比这短的音丢掉
const SNAP = 4 // 拖动吸附到四分之一拍，按住 Alt 不吸附
const EDGE_PX = 5 // 离音符两端这么近时拖动改起止，而不是整体移动
const NONE = new Set<number>()
const UNDO_MAX = 200

const melody = computed(() => props.parts.find(p => p.melody))
const editing = ref(false)
const sel = shallowRef<Set<number>>(NONE) // 选中的旋律音符（下标）
const undoStack = shallowRef<NoteData[][]>([])
const redoStack = shallowRef<NoteData[][]>([])
let lastEmitted: NoteData[] | null = null

type DragMode = 'move' | 'start' | 'end'
interface Drag {
  mode: DragMode
  index: number // 抓着的那个音
  origs: Map<number, NoteData> // 跟着动的音：整体移动时是全部选中的，改起止时只有抓着的
  t0: number
  p0: number
  notes: Map<number, NoteData> // 拖动中的样子，松手才提交
  first: number // 跟着动的音里最早的起点、最低和最高的音高：整组不能拖出 0 秒和音域
  pLo: number
  pHi: number
}
const drag = shallowRef<Drag | null>(null)

/** 框选：画布坐标的矩形；base 是按住 Shift 开始框选时已经选中的 */
interface Marquee {
  x0: number
  y0: number
  x1: number
  y1: number
  base: Set<number>
}
const marquee = shallowRef<Marquee | null>(null)

// 旋律从外面换了（换歌、恢复模型结果）：之前的撤销记录对不上了
watch(
  () => melody.value?.notes,
  n => {
    if (n === lastEmitted) return
    undoStack.value = []
    redoStack.value = []
    sel.value = NONE
  },
)

/**
 * 排序并保持单音：focus（刚改的那些音）占住自己的时间段，和它们重叠的别的音被截短，截没了就去掉；
 * 别的音之间重叠的，前一个让后一个。返回新音符和 focus 的新下标。
 */
function normalize(list: NoteData[], focus: Set<number>): { notes: NoteData[]; focus: Set<number> } {
  const fs = [...focus].map(i => list[i]).sort((a, b) => a.onset - b.onset)
  // 没碰到的音原样留着（撤销记录之间共用），只有被截的才复制
  const cut = (n: NoteData, onset: number, offset: number) => (onset === n.onset && offset === n.offset ? n : { ...n, onset, offset })
  const others: NoteData[] = []
  list.forEach((n, i) => {
    if (focus.has(i)) return
    let { onset, offset } = n
    // fs 按起点排好、互不重叠：从第一个结束在 onset 之后的开始看
    for (let k = lowerBound(fs, onset); k < fs.length && fs[k].onset < offset; k++) {
      const f = fs[k]
      if (onset < f.onset) offset = Math.min(offset, f.onset)
      else onset = Math.max(onset, f.offset)
    }
    if (offset - onset >= MIN_DUR) others.push(cut(n, onset, offset))
  })
  others.sort((a, b) => a.onset - b.onset)
  for (let i = 0; i + 1 < others.length; i++) {
    if (others[i].offset > others[i + 1].onset) others[i] = cut(others[i], others[i].onset, others[i + 1].onset)
  }
  const fset = new Set(fs)
  const notes = [...others, ...fs].sort((a, b) => a.onset - b.onset)
  const idx = new Set<number>()
  notes.forEach((n, i) => fset.has(n) && idx.add(i))
  return { notes, focus: idx }
}

/** fs 里第一个 offset 大于 t 的下标 */
function lowerBound(fs: NoteData[], t: number): number {
  let lo = 0
  let hi = fs.length
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (fs[mid].offset <= t) lo = mid + 1
    else hi = mid
  }
  return lo
}

function commit(next: NoteData[], focus: Set<number>) {
  const m = melody.value
  if (!m) return
  const r = normalize(next, focus)
  undoStack.value = [...undoStack.value.slice(1 - UNDO_MAX), m.notes]
  redoStack.value = []
  lastEmitted = r.notes
  sel.value = r.focus
  emit('edit', m.id, r.notes)
}

/** 撤销、重做：换成栈顶那份，当前这份压到另一个栈 */
function travel(from: typeof undoStack, to: typeof undoStack) {
  const m = melody.value
  const notes = from.value.at(-1)
  if (!m || !notes) return
  from.value = from.value.slice(0, -1)
  to.value = [...to.value, m.notes]
  lastEmitted = notes
  sel.value = NONE
  emit('edit', m.id, notes)
}
const undo = () => travel(undoStack, redoStack)
const redo = () => travel(redoStack, undoStack)

const { confirm } = useConfirm()
async function reset() {
  const m = melody.value
  if (!m) return
  const yes = await confirm({ title: '恢复模型结果？', message: '对旋律的全部修改会丢掉。', confirmLabel: '恢复', danger: true })
  if (yes) emit('reset', m.id)
}

function audition(pitch: number) {
  if (melody.value) engine.audition(melody.value.id, pitch)
}

/** t 所在的拍：[起点, 拍长]；拍网格外为 null */
function beatAt(t: number): [number, number] | null {
  const b = props.analysis.grid.beats
  let lo = 0
  let hi = b.length - 1
  if (hi < 1 || t < b[0] || t >= b[hi]) return null
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1
    if (b[mid] <= t) lo = mid
    else hi = mid
  }
  return [b[lo], b[lo + 1] - b[lo]]
}

/** 吸附到 1/SNAP 拍；拍网格外不吸附 */
function snap(t: number): number {
  const beat = beatAt(t)
  if (!beat) return t
  const [start, len] = beat
  return start + (Math.round(((t - start) / len) * SNAP) / SNAP) * len
}

/** 一组音整体移调 dp 个半音，夹在 MIDI 音域里 */
const clampDp = (dp: number, pLo: number, pHi: number) => Math.min(127 - pHi, Math.max(-pLo, dp))

/** 音符在画布上的矩形 [x0, y0, x1, y1] */
function box(n: NoteData, g = geom()): [number, number, number, number] {
  const x0 = g.x(n.onset)
  return [x0, g.y(n.pitch), Math.max(g.x(n.offset), x0 + 6), g.y(n.pitch) + g.rowH]
}

/** 鼠标下的旋律音符和要拖的部位 */
function hit(px: number, py: number): { index: number; mode: DragMode } | null {
  const m = melody.value
  if (!m || !shown(m)) return null
  const g = geom()
  const p = g.pitch(py)
  for (let i = m.notes.length - 1; i >= 0; i--) {
    const n = m.notes[i]
    if (n.pitch !== p) continue
    const [x0, , x1] = box(n, g)
    if (px < x0 - 2 || px > x1 + 2) continue
    if (x1 - x0 >= EDGE_PX * 3) {
      if (px - x0 <= EDGE_PX) return { index: i, mode: 'start' }
      if (x1 - px <= EDGE_PX) return { index: i, mode: 'end' }
    }
    return { index: i, mode: 'move' }
  }
  return null
}

/** 拖到 (px, py) 时跟着动的音变成什么样。整体移动按抓着的那个音吸附，其余的保持相对位置 */
function dragged(d: Drag, px: number, py: number, free: boolean): Map<number, NoteData> {
  const g = geom()
  const t = g.time(px)
  const s = (v: number) => (free ? v : snap(v))
  const o = d.origs.get(d.index)!
  if (d.mode !== 'move') {
    const n = d.mode === 'start'
      ? { ...o, onset: Math.max(0, Math.min(s(t), o.offset - MIN_DUR)) }
      : { ...o, offset: Math.max(s(t), o.onset + MIN_DUR) }
    return new Map([[d.index, n]])
  }
  const dt = Math.max(-d.first, s(o.onset + t - d.t0) - o.onset)
  const dp = clampDp(g.pitch(py) - d.p0, d.pLo, d.pHi)
  return new Map([...d.origs].map(([i, n]) => [i, { ...n, onset: n.onset + dt, offset: n.offset + dt, pitch: n.pitch + dp }]))
}

function toggled(s: Set<number>, i: number): Set<number> {
  const next = new Set(s)
  if (!next.delete(i)) next.add(i)
  return next
}

function onPointerDown(e: PointerEvent) {
  if (e.button !== 0 || e.offsetX < KEY_W) return
  if (!editing.value) {
    engine.seek(geom().time(e.offsetX))
    return
  }
  const c = canvas.value!
  c.focus()
  c.setPointerCapture(e.pointerId)
  const h = hit(e.offsetX, e.offsetY)
  if (!h) {
    // 空白处：拖开是框选，原地松手是跳到这里（onPointerUp）
    const base = e.shiftKey ? sel.value : NONE
    marquee.value = { x0: e.offsetX, y0: e.offsetY, x1: e.offsetX, y1: e.offsetY, base }
    return
  }
  const notes = melody.value!.notes
  audition(notes[h.index].pitch)
  if (e.shiftKey) {
    sel.value = toggled(sel.value, h.index)
    return
  }
  if (!sel.value.has(h.index)) sel.value = new Set([h.index])
  const group = h.mode === 'move' ? sel.value : new Set([h.index])
  const origs = new Map([...group].map(i => [i, notes[i]]))
  const all = [...origs.values()]
  const g = geom()
  drag.value = {
    mode: h.mode,
    index: h.index,
    origs,
    t0: g.time(e.offsetX),
    p0: g.pitch(e.offsetY),
    notes: origs,
    first: Math.min(...all.map(n => n.onset)),
    pLo: Math.min(...all.map(n => n.pitch)),
    pHi: Math.max(...all.map(n => n.pitch)),
  }
}

function onPointerMove(e: PointerEvent) {
  const d = drag.value
  const mq = marquee.value
  const c = canvas.value
  if (!c) return
  if (mq) {
    const r = { ...mq, x1: e.offsetX, y1: e.offsetY }
    marquee.value = r
    const [ax, bx] = [Math.min(r.x0, r.x1), Math.max(r.x0, r.x1)]
    const [ay, by] = [Math.min(r.y0, r.y1), Math.max(r.y0, r.y1)]
    const g = geom()
    const next = new Set(r.base)
    melody.value?.notes.forEach((n, i) => {
      const [x0, y0, x1, y1] = box(n, g)
      if (x1 >= ax && x0 <= bx && y1 >= ay && y0 <= by) next.add(i)
    })
    sel.value = next
    return
  }
  if (!d) {
    const h = editing.value ? hit(e.offsetX, e.offsetY) : null
    c.style.cursor = !h ? 'crosshair' : h.mode === 'move' ? 'grab' : 'ew-resize'
    return
  }
  const notes = dragged(d, e.offsetX, e.offsetY, e.altKey)
  const grabbed = notes.get(d.index)!
  if (grabbed.pitch !== d.notes.get(d.index)!.pitch) audition(grabbed.pitch)
  drag.value = { ...d, notes }
}

function onPointerUp(e: PointerEvent) {
  const mq = marquee.value
  marquee.value = null
  if (mq) {
    // 没拖开：只是点了一下空白
    if (Math.hypot(mq.x1 - mq.x0, mq.y1 - mq.y0) < 4) {
      sel.value = mq.base
      engine.seek(geom().time(e.offsetX))
    }
    return
  }
  const d = drag.value
  drag.value = null
  if (!d || !melody.value) return
  // 一组音动得一样，看抓着的那个就知道动没动（拖出去又拖回原位也算没动）
  const [a, b] = [d.origs.get(d.index)!, d.notes.get(d.index)!]
  if (a.onset === b.onset && a.offset === b.offset && a.pitch === b.pitch) return
  const next = melody.value.notes.slice()
  for (const [i, n] of d.notes) next[i] = n
  commit(next, new Set(d.notes.keys()))
}

function onDblClick(e: MouseEvent) {
  const m = melody.value
  if (!editing.value || !m || e.offsetX < KEY_W || hit(e.offsetX, e.offsetY)) return
  const g = geom()
  const t = e.altKey ? g.time(e.offsetX) : snap(g.time(e.offsetX))
  // 新音符长一拍（按这里的拍长，网格外半秒）
  const beat = beatAt(t)?.[1] ?? 0.5
  const pitch = g.pitch(e.offsetY)
  const next = [...m.notes, { onset: Math.max(0, t), offset: Math.max(0, t) + beat, pitch, velocity: 80 }]
  commit(next, new Set([next.length - 1]))
  audition(pitch)
}

/** 选中的音不在视窗里就挪过去 */
function reveal(n: NoteData) {
  const span = ((host.value?.clientWidth ?? 0) - KEY_W) / pxPerSec.value
  if (n.onset < view.value || n.offset > view.value + span) view.value = Math.max(0, n.onset - span * 0.3)
}

function onKeyDown(e: KeyboardEvent) {
  const m = melody.value
  if (!editing.value || !m) return
  const mod = e.ctrlKey || e.metaKey
  const key = e.key.toLowerCase()
  const s = sel.value
  if (mod && key === 'z') e.shiftKey ? redo() : undo()
  else if (mod && key === 'y') redo()
  else if (mod && key === 'a') sel.value = new Set(m.notes.keys())
  else if (s.size && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
    const ps = [...s].map(i => m.notes[i].pitch)
    const dp = clampDp((e.key === 'ArrowUp' ? 1 : -1) * (e.shiftKey ? 12 : 1), Math.min(...ps), Math.max(...ps))
    if (!dp) return
    const next = m.notes.map((n, i) => (s.has(i) ? { ...n, pitch: n.pitch + dp } : n))
    commit(next, s)
    if (s.size === 1) audition(next[[...s][0]].pitch)
  } else if (s.size && (e.key === 'Delete' || e.key === 'Backspace')) {
    commit(m.notes.filter((_, i) => !s.has(i)), NONE)
  } else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    if (!m.notes.length) return
    const right = e.key === 'ArrowRight'
    // 从选中的最右（往右）或最左（往左）那个音开始换；没选中就从播放头开始
    const cur = s.size ? (right ? Math.max(...s) : Math.min(...s)) : m.notes.findIndex(n => n.onset >= now.value) - (right ? 1 : 0)
    const i = Math.min(m.notes.length - 1, Math.max(0, cur + (right ? 1 : -1)))
    sel.value = new Set([i])
    reveal(m.notes[i])
    audition(m.notes[i].pitch)
  } else if (e.key === 'Escape') sel.value = NONE
  else return
  e.preventDefault()
  e.stopPropagation()
}

function toggleEditing() {
  editing.value = !editing.value
  sel.value = NONE
  if (editing.value) canvas.value?.focus()
}

// ---------------------------------------------------------------- 绘制

function draw() {
  const c = canvas.value
  const h = host.value
  if (!c || !h) return
  const w = h.clientWidth
  const H = height.value
  const dpr = window.devicePixelRatio || 1
  if (c.width !== w * dpr || c.height !== H * dpr) {
    c.width = w * dpr
    c.height = H * dpr
    c.style.width = `${w}px`
    c.style.height = `${H}px`
  }
  const ctx = c.getContext('2d')!
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.fillStyle = COLORS.surface
  ctx.fillRect(0, 0, w, H)

  const { lo, hi, rowH, x, y } = geom()
  const t1 = view.value + (w - KEY_W) / pxPerSec.value

  // 黑键行
  for (let p = lo; p <= hi; p++) {
    if ([1, 3, 6, 8, 10].includes(p % 12)) {
      ctx.fillStyle = COLORS['surface-2']
      ctx.fillRect(KEY_W, y(p), w - KEY_W, rowH)
    }
  }
  // 拍线与小节线
  const { beats, bar_starts } = props.analysis.grid
  const barSet = new Set(bar_starts)
  beats.forEach((b, i) => {
    if (b < view.value - 1 || b > t1) return
    ctx.strokeStyle = barSet.has(i) ? COLORS['chart-axis'] : COLORS['chart-grid']
    ctx.lineWidth = barSet.has(i) ? 1 : 0.7
    ctx.beginPath()
    ctx.moveTo(Math.round(x(b)) + 0.5, 0)
    ctx.lineTo(Math.round(x(b)) + 0.5, H)
    ctx.stroke()
  })
  // 和弦名
  ctx.font = `500 11px ${COLORS.fontBody}`
  ctx.fillStyle = COLORS['text-2']
  for (const ch of props.analysis.chords) {
    if (ch.root === null || ch.end < view.value || ch.start > t1) continue
    ctx.fillText(ch.symbol, x(ch.start) + 3, 13)
  }
  // 音符：伴奏在下层，人声在最上；编辑旋律时别的声部淡下去
  const d = drag.value
  const selBoxes: [number, number, number, number][] = []
  for (const part of layers.value) {
    if (!shown(part)) continue
    const edit = editing.value && part.melody
    ctx.fillStyle = partColor(part.id)
    const dim = editing.value && !part.melody ? 0.3 : 1
    for (let i = 0; i < part.notes.length; i++) {
      const n = (edit && d?.notes.get(i)) || part.notes[i]
      if (n.offset < view.value || n.onset > t1) continue
      const nx = x(n.onset)
      const nw = Math.max(2, (n.offset - n.onset) * pxPerSec.value - 1)
      ctx.globalAlpha = dim * (part.id === 'other' ? 0.35 + (n.velocity / 127) * 0.5 : 1)
      ctx.fillRect(nx, y(n.pitch) + 1, nw, Math.max(2, rowH - 2))
      if (edit && sel.value.has(i)) selBoxes.push([nx, y(n.pitch) + 1, nw, Math.max(2, rowH - 2)])
    }
    ctx.globalAlpha = 1
  }
  // 歌词：字写在旋律音符的左上方
  const mel = melody.value
  if (mel && shown(mel)) {
    ctx.font = `500 12px ${COLORS.fontBody}`
    ctx.fillStyle = COLORS.text
    ctx.textBaseline = 'bottom'
    const edit = editing.value
    for (let i = 0; i < mel.notes.length; i++) {
      const n = (edit && d?.notes.get(i)) || mel.notes[i]
      if (!n.lyric || n.offset < view.value || n.onset > t1) continue
      ctx.fillText(n.lyric, x(n.onset), y(n.pitch) - 1)
    }
    ctx.textBaseline = 'alphabetic'
  }
  ctx.strokeStyle = COLORS.now
  ctx.lineWidth = 2
  for (const [bx, by, bw, bh] of selBoxes) ctx.strokeRect(bx - 1.5, by - 1.5, bw + 3, bh + 3)
  // 框选的范围
  const mq = marquee.value
  if (mq) {
    ctx.globalAlpha = 0.12
    ctx.fillStyle = COLORS.now
    ctx.fillRect(mq.x0, mq.y0, mq.x1 - mq.x0, mq.y1 - mq.y0)
    ctx.globalAlpha = 1
    ctx.lineWidth = 1
    ctx.strokeRect(mq.x0 + 0.5, mq.y0 + 0.5, mq.x1 - mq.x0, mq.y1 - mq.y0)
  }
  // 琴键
  ctx.fillStyle = COLORS.surface
  ctx.fillRect(0, 0, KEY_W, H)
  ctx.strokeStyle = COLORS.line
  ctx.beginPath()
  ctx.moveTo(KEY_W - 0.5, 0)
  ctx.lineTo(KEY_W - 0.5, H)
  ctx.stroke()
  ctx.font = `9px ${COLORS.fontMono}`
  ctx.fillStyle = COLORS['text-3']
  for (let p = lo; p <= hi; p++) if (p % 12 === 0) ctx.fillText(`C${p / 12 - 1}`, 4, y(p) + rowH - 2)
  // 播放头
  const px = x(now.value)
  if (px >= KEY_W) {
    ctx.strokeStyle = COLORS.now
    ctx.lineWidth = 1.5
    ctx.beginPath()
    ctx.moveTo(px, 0)
    ctx.lineTo(px, H)
    ctx.stroke()
  }
}

let raf = 0
function loop() {
  const w = host.value?.clientWidth ?? 0
  const span = (w - KEY_W) / pxPerSec.value
  if (engine.state.playing && !drag.value && !marquee.value && (now.value > view.value + span * 0.8 || now.value < view.value)) {
    view.value = Math.max(0, now.value - span * 0.2)
  }
  draw()
  raf = requestAnimationFrame(loop)
}

onMounted(() => {
  readColors()
  loop()
})
onBeforeUnmount(() => cancelAnimationFrame(raf))
// 声部换了（换歌）才要重读各声部的颜色；画面每帧都重画
watch(() => props.parts.map(p => p.id).join(), readColors)
// 换配色后重读一次 token
watch(scheme, () => requestAnimationFrame(readColors))

function onWheel(e: WheelEvent) {
  e.preventDefault()
  if (e.ctrlKey || e.metaKey) {
    const anchor = view.value + (e.offsetX - KEY_W) / pxPerSec.value
    pxPerSec.value = Math.min(600, Math.max(15, pxPerSec.value * (e.deltaY > 0 ? 0.85 : 1.18)))
    view.value = Math.max(0, anchor - (e.offsetX - KEY_W) / pxPerSec.value)
  } else {
    const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY
    view.value = Math.max(0, Math.min(props.analysis.duration, view.value + d / pxPerSec.value))
  }
}

/** 拖卷帘底边调高度 */
function startResize(e: PointerEvent) {
  const el = e.currentTarget as HTMLElement
  el.setPointerCapture(e.pointerId)
  const y0 = e.clientY
  const h0 = height.value
  const move = (ev: PointerEvent) => (height.value = Math.min(MAX_H, Math.max(MIN_H, h0 + ev.clientY - y0)))
  const up = () => {
    el.removeEventListener('pointermove', move)
    el.removeEventListener('pointerup', up)
  }
  el.addEventListener('pointermove', move)
  el.addEventListener('pointerup', up)
}

/** 键盘也能调：↑↓ 每次 40px */
function onResizeKey(e: KeyboardEvent) {
  const d = e.key === 'ArrowDown' ? 40 : e.key === 'ArrowUp' ? -40 : 0
  if (!d) return
  e.preventDefault()
  height.value = Math.min(MAX_H, Math.max(MIN_H, height.value + d))
}

/** 卷帘上的手势和按键；编辑旋律时多出后面两组 */
const HELP = computed(() => [
  { title: '视图', rows: [['平移', '滚轮'], ['缩放', 'Ctrl', '滚轮']] },
  ...(editing.value
    ? [
        { title: '鼠标', rows: [['框选', '拖空白处'], ['加选', 'Shift', '拖'], ['移动、改音高', '拖音符'], ['改起止', '拖两端'], ['不吸附拍子', 'Alt', '拖'], ['加音符', '双击空白']] },
        { title: '键盘', rows: [['改音高', '↑', '↓'], ['移八度', 'Shift', '↑', '↓'], ['换选中的音', '←', '→'], ['删除', 'Delete'], ['全选', 'Ctrl', 'A'], ['撤销', 'Ctrl', 'Z'], ['重做', 'Ctrl', 'Shift', 'Z']] },
      ]
    : []),
])
</script>

<template>
  <div class="roll">
    <div class="legend">
      <label v-for="p in [...layers].reverse()" :key="p.id" class="choice">
        <input type="checkbox" class="checkbox" :checked="shown(p)" @change="visible[p.id] = ($event.target as HTMLInputElement).checked" />
        <span class="swatch" :style="{ background: `var(--part-${p.id}, var(--chart-other))` }" aria-hidden="true" />{{ p.label }}
        <span v-if="p.edited" class="chip chip--sm">已修改</span>
      </label>
      <div class="roll__tools">
        <template v-if="melody && editing">
          <RButton icon="i-jannchie-undo" label="撤销" size="sm" :disabled="!undoStack.length" @click="undo" />
          <RButton icon="i-jannchie-redo" label="重做" size="sm" :disabled="!redoStack.length" @click="redo" />
          <RButton v-if="melody.edited" icon="i-jannchie-reset" size="sm" variant="ghost" @click="reset">恢复模型结果</RButton>
        </template>
        <RButton v-if="melody" icon="i-jannchie-edit" size="sm" :pressed="editing" @click="toggleEditing">编辑{{ melody.label }}</RButton>
        <RPopover align="end">
          <template #trigger="{ toggle, attrs }">
            <RButton icon="i-jannchie-keyboard" label="操作说明" size="sm" v-bind="attrs" @click="toggle" />
          </template>
          <div class="max-h-[70vh] w-64 overflow-y-auto p-3">
            <section v-for="g in HELP" :key="g.title" class="help">
              <h3 class="group-label px-0">{{ g.title }}</h3>
              <dl class="shortcuts">
                <div v-for="[name, ...keys] in g.rows" :key="name" class="shortcuts__row">
                  <dt>{{ name }}</dt>
                  <dd><kbd v-for="k in keys" :key="k" class="kbd">{{ k }}</kbd></dd>
                </div>
              </dl>
            </section>
          </div>
        </RPopover>
      </div>
    </div>
    <div ref="host" class="canvas-host">
      <canvas
        ref="canvas"
        tabindex="0"
        :data-own-arrows="editing || undefined"
        @wheel="onWheel"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointercancel="drag = null; marquee = null"
        @dblclick="onDblClick"
        @keydown="onKeyDown"
      />
    </div>
    <div
      class="roll__resize"
      role="separator"
      aria-orientation="horizontal"
      aria-label="卷帘高度"
      :aria-valuenow="Math.round(height)"
      :aria-valuemin="MIN_H"
      :aria-valuemax="MAX_H"
      tabindex="0"
      @pointerdown.prevent="startResize"
      @keydown="onResizeKey"
    />
  </div>
</template>

<style scoped>
.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem 1rem;
  align-items: center;
  padding: 0 0 0.625rem;
}
.help + .help {
  margin-top: 0.75rem;
}
.roll__tools {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  margin-left: auto;
}
.canvas-host {
  overflow: hidden;
  border-radius: var(--radius-md);
  border: 1px solid var(--line);
}
.roll__resize {
  height: 0.75rem;
  margin-top: 0.125rem;
  border-radius: var(--radius-full);
  cursor: ns-resize;
  touch-action: none;
  position: relative;
}
.roll__resize::after {
  content: '';
  position: absolute;
  left: 50%;
  top: 50%;
  width: 2.5rem;
  height: 4px;
  border-radius: var(--radius-full);
  background: var(--line-2);
  transform: translate(-50%, -50%);
  transition: background var(--duration-base) var(--ease);
}
.roll__resize:hover::after,
.roll__resize:focus-visible::after {
  background: var(--text-3);
}
.roll__resize:focus-visible {
  outline: none;
}
canvas {
  display: block;
  cursor: crosshair;
  touch-action: none;
}
canvas:focus-visible {
  outline: 2px solid var(--focus);
  outline-offset: -2px;
}
</style>
