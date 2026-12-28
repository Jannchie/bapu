<script setup lang="ts">
import type * as alphaTab from '@coderline/alphatab'
import { RSegmented } from '@roku-ui/vue'
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import {
  bendAt, fretAt, isStringed, LAYERS, layers, momentAt, NAMINGS, naming, neckOf, noteName, sameMoment,
  type FretNote, type Hand, type Layer, type Moment, type Position,
} from '../fretboard'
import { toggle } from '../score-look'
import { reduced } from '../scroll'
import { revisionOf } from '../shift'

/**
 * 跟着播放走的指板图，粘在谱面底下。三层叠着：全曲用到的位置、手在这个把位里接下来要弹的、正在响的。
 * 按把位而不是按小节分：手不在小节线上移动。这个把位弹完了就显示下一个的，换把前框出要去的地方。
 */
const props = defineProps<{
  /** 谱面上显示着的轨，没有弦的会跳过；有几轨时可以挑 */
  tracks: alphaTab.model.Track[]
  /** 现在的位置。每帧都在变，所以传函数，只有用到它的计算跟着变。null：位置不可信（录音没对齐） */
  position: () => Position | null
  playing: boolean
}>()

const stringed = computed(() => props.tracks.filter(isStringed))
const picked = ref(-1)
const track = computed(() => stringed.value.find(t => t.index === picked.value) ?? stringed.value[0])
const neck = computed(() => {
  const t = track.value
  if (!t) return null
  revisionOf(t) // 移位是原地改谱，改了要重算
  return neckOf(t)
})

/** 位置每帧都变，下面几个计算合用一次的结果 */
const at = computed(() => props.position())

const has = (layer: Layer) => layers.value.includes(layer)

/* 画布：弦距 GAP；空弦画在琴枕左边 */
const GAP = 24
const LEFT = 64
const TOP = 26
const frets = computed(() => {
  const used = neck.value?.bars.flatMap(b => b.map(n => n.fret)) ?? []
  return Math.max(15, ...new Set(used))
})
/** 一品多宽。品多的收窄一些，不然整条缩得太小看不清字 */
const cell = computed(() => Math.max(40, Math.min(56, 840 / frets.value)))
const strings = computed(() => neck.value?.tuning.length ?? 6)
const width = computed(() => LEFT + frets.value * cell.value + 12)
const bottom = computed(() => TOP + (strings.value - 1) * GAP)
/** 手指按的地方：贴近品丝，不在品格正中。品可以是小数（滑弦的途中） */
const x = (fret: number) => (fret < 1 ? LEFT - 20 + fret * (cell.value * 0.66 + 20) : LEFT + (fret - 0.34) * cell.value)
/** 品格正中：品记和品数 */
const middle = (fret: number) => LEFT + (fret - 0.5) * cell.value
const y = (string: number) => TOP + (string - 1) * GAP

const pitchAt = (n: { string: number; fret: number }) => neck.value!.tuning[n.string - 1] + neck.value!.capo + n.fret
/** 一个音实际响的音的名字，up 是推弦、滑弦高出的半音 */
const pitchOf = (n: FretNote, up = 0) => (n.dead ? '×' : noteName(pitchAt(n) + n.harmonic + up, n.key, naming.value, up ? undefined : n.accidental))
/** 正在弹的小节的调号，转调的曲子里全曲那层的名字跟着它 */
const key = computed(() => neck.value?.keys[at.value?.bar ?? 0] ?? 0)
/** 全曲那层的名字：升降号照谱上写的，调号不同的小节里除外 */
const nameInAll = (n: FretNote) => noteName(pitchAt(n), key.value, naming.value, n.key === key.value ? n.accidental : undefined)
const spot = (n: FretNote) => `${n.string}:${n.fret}${n.dead ? 'x' : ''}`

/** 同一个位置只留一个（最先弹的） */
function unique(notes: FretNote[]) {
  const seen = new Map<string, FretNote>()
  for (const n of notes) if (!seen.has(spot(n))) seen.set(spot(n), n)
  return [...seen.values()]
}

const all = computed(() => unique(neck.value?.bars.flat().filter(n => !n.dead) ?? []))

/** 画面只在音或把位变了时才变：内容没变就交回上次的对象，不往下传 */
const moment = computed<Moment | null>(old => {
  const m = neck.value && at.value && momentAt(neck.value, at.value)
  return m && old && sameMoment(old, m) ? old : m
})
const live = computed(() => {
  const m = moment.value
  if (!m) return { now: [], next: [], later: [], hands: [] }
  const busy = new Set(has('now') ? m.now.map(spot) : [])
  const rest = unique(m.coming).filter(n => !busy.has(spot(n)))
  const first = new Set(m.coming.slice(0, m.soon))
  return { now: m.now, next: rest.filter(n => first.has(n)), later: rest.filter(n => !first.has(n)), hands: m.hands }
})
/** 把位框：从食指那一品到小指，至少四品 */
const handBox = (h: Hand) => ({
  x: LEFT + (h.low - 1) * cell.value,
  width: (Math.min(frets.value, Math.max(h.low + 3, h.high)) - h.low + 1) * cell.value,
})

/** 从 from 滑或连到 to 的箭头，两头让开音的圆点。滑弦是和弦平行的直线，击勾弦是弧线，都在弦的上方，不和亮着的弦混在一起 */
function arrow(n: FretNote, to: number, slide: boolean) {
  const dir = Math.sign(to - n.fret)
  const [a, b, v] = [x(n.fret), x(to), y(n.string)]
  if (slide) return `M${a + dir * 10} ${v - 9}L${b - dir * 11} ${v - 9}`
  return `M${a + dir * 9} ${v - 9}Q${(a + b) / 2} ${v - 22} ${b - dir * 10} ${v - 11}`
}
/** 正在响的弦 */
const ringing = computed(() => new Set(has('now') ? live.value.now.map(n => n.string) : []))
/** 按着一根弦的手指此刻的样子 */
interface Finger {
  id: number
  fret: number
  /** 推高了几个半音 */
  by: number
  /** 揉弦时弦此刻抖开多少 */
  wobble: number
  /** 正要滑去的品，不滑是 -1 */
  to: number
}
/** 每根弦上的手指该在哪。写成字符串，没变就不动 */
const goal = computed(() => {
  const tick = at.value?.tick
  if (tick === undefined || !has('now')) return '[]'
  return JSON.stringify(live.value.now.map(n => ({
    string: n.string,
    id: n.id,
    fret: +fretAt(n, tick).toFixed(2),
    by: +bendAt(n, tick).toFixed(2),
    to: n.to?.slide ? n.to.fret : -1,
    vibrato: n.vibrato,
  })))
})
type Goal = Omit<Finger, 'wobble'> & { string: number; vibrato: boolean }
const fingers = shallowRef(new Map<number, Finger>())
let frame = 0
/**
 * 把手指挪向 goal：滑弦时圆圈沿着弦走，推弦时弦在按着的那一品弯出去、推多高弯多少。
 * 播放位置一秒只报十来次，照着摆会一顿一顿，所以每帧往目标靠一段；松开推弦时弦也是这样弹回来
 */
function settle() {
  frame = 0
  const goals = new Map((JSON.parse(goal.value) as Goal[]).map(g => [g.string, g]))
  const shaking = props.playing && !reduced.matches
  let moving = false
  const ease = (from: number, to: number) => {
    if (reduced.matches || Math.abs(to - from) < 0.02) return to
    moving = true
    return from + (to - from) * 0.25
  }
  const next = new Map<number, Finger>()
  for (const string of new Set([...fingers.value.keys(), ...goals.keys()])) {
    const from = fingers.value.get(string)
    const to = goals.get(string)
    const by = ease(from?.by ?? 0, to?.by ?? 0)
    if (!to) {
      if (by) next.set(string, { ...from!, by, wobble: 0 })
      continue
    }
    // 换了一个音：是滑过来的就接着滑完，否则直接按到新的品上
    const same = from && (from.id === to.id || from.to === to.fret)
    const wobble = to.vibrato && shaking ? Math.sin(performance.now() / 28) * 2.5 : 0
    if (to.vibrato && shaking) moving = true
    next.set(string, { id: to.id, to: to.to, fret: same ? ease(from.fret, to.fret) : to.fret, by, wobble })
  }
  fingers.value = next
  if (moving) frame = requestAnimationFrame(settle)
}
watch([goal, () => props.playing], () => (frame ||= requestAnimationFrame(settle)), { immediate: true })
onBeforeUnmount(() => cancelAnimationFrame(frame))

/** 弦被推开了多远：细的三根往粗弦那边推，粗的往细弦那边拉。推一个全音 14 */
function push(string: number) {
  const f = fingers.value.get(string)
  return f ? f.by * (string <= strings.value / 2 ? 7 : -7) + f.wobble : 0
}
function stringPath(string: number) {
  const v = y(string)
  const off = push(string)
  const bend = off ? `L${x(fingers.value.get(string)!.fret)} ${v + off}` : ''
  return `M${LEFT} ${v}${bend}L${LEFT + frets.value * cell.value} ${v}`
}
/** 正在响的音画在哪、写什么音名：滑弦、推弦时跟着变 */
function sounding(n: FretNote) {
  const f = fingers.value.get(n.string)
  const { fret, by } = f?.id === n.id ? f : { fret: fretAt(n, n.start), by: 0 }
  return {
    at: `translate(${x(fret)} ${y(n.string) + push(n.string)})`,
    name: pitchOf(n, Math.round(fret) - n.fret + Math.round(by)),
  }
}
/** 正在响的和马上要弹的音上的连线 */
const links = computed(() => {
  const { now, next } = live.value
  const lines: { key: string; d: string; soon: boolean }[] = []
  const add = (n: FretNote, soon: boolean) => {
    const v = y(n.string) - 9
    const at = x(n.fret)
    if (n.to && n.to.fret !== n.fret) lines.push({ key: `${n.id}to`, d: arrow(n, n.to.fret, n.to.slide), soon })
    if (n.trill && n.trill !== n.fret) lines.push({ key: `${n.id}trill`, d: arrow(n, n.trill, false), soon })
    if (n.slideIn) lines.push({ key: `${n.id}in`, d: `M${at + n.slideIn * 36} ${v}L${at + n.slideIn * 11} ${v}`, soon })
    if (n.slideOut) lines.push({ key: `${n.id}out`, d: `M${at + n.slideOut * 10} ${v}L${at + n.slideOut * 36} ${v}`, soon })
  }
  if (has('now')) now.forEach(n => add(n, false))
  // 滑过去又滑回来的，先只画去的那一趟，不然两个箭头叠成双向的
  const back = (n: FretNote) => now.some(m => m.string === n.string && m.fret === n.to?.fret)
  if (has('hand')) next.filter(n => !has('now') || !back(n)).forEach(n => add(n, true))
  return lines
})

/** 技巧写在音的斜上方、两根弦之间，不压着上一根弦的音；连线在右边时写到左边 */
const markSide = (n: FretNote) =>
  (n.to && n.to.fret > n.fret) || n.slideOut === 1 || n.slideIn === 1 || n.pulled ? -1 : 1

/** 圆点。带升降号的名字宽，拉成胶囊形才看得清 */
function pill(r: number, name: string) {
  const half = r + (name.length - 1) * 3.5
  return { x: -half, y: -r, width: half * 2, height: r * 2, rx: r }
}

/** 全曲那层之上的圆点，后面的压在前面的上面 */
interface Dot {
  key: string
  look: string
  at: string
  r: number
  name: string
  struck?: boolean
  marks: string
  side: number
}
const dots = computed(() => {
  const { now, next, later } = live.value
  const list: Dot[] = []
  const put = (n: FretNote, fret = n.fret) => `translate(${x(fret)} ${y(n.string)})`
  const dead = (n: FretNote) => (n.dead ? ' is-dead' : '')
  const coming = (n: FretNote, soon: boolean): Dot => ({
    key: spot(n), look: `is-coming${soon ? ' is-next' : ''}${dead(n)}`, at: put(n), r: 10, name: pitchOf(n),
    marks: soon ? n.marks.join(' ') : '', side: markSide(n),
  })
  if (has('hand')) list.push(...later.map(n => coming(n, false)), ...next.map(n => coming(n, true)))
  if (!has('now')) return list
  for (const n of now) {
    if (n.trill) list.push({ key: `t${n.id}`, look: 'is-coming is-next', at: put(n, n.trill), r: 10, name: pitchOf(n, n.trill - n.fret), marks: '', side: 1 })
  }
  for (const n of now) {
    list.push({ key: `n${n.id}`, look: `is-now${dead(n)}`, ...sounding(n), r: 11, struck: !n.held && !n.slid, marks: n.marks.join(' '), side: markSide(n) })
  }
  return list
})

/** 窄屏上指板放不下：正在弹和马上要弹的音跑出画面时，把它们挪到中间 */
const scroller = ref<HTMLElement>()
watch([live, scroller], () => {
  const el = scroller.value
  const at = [...live.value.now, ...live.value.next].map(n => x(n.fret))
  if (!el || !at.length || el.scrollWidth <= el.clientWidth) return
  const scale = el.scrollWidth / width.value
  const from = (Math.min(...at) - 16) * scale
  const to = (Math.max(...at) + 16) * scale
  if (from >= el.scrollLeft && to <= el.scrollLeft + el.clientWidth) return
  el.scrollTo({ left: (from + to - el.clientWidth) / 2, behavior: reduced.matches ? 'auto' : 'smooth' })
}, { flush: 'post' })

const INLAYS = [3, 5, 7, 9, 12, 15, 17, 19, 21, 24]
</script>

<template>
  <section v-if="neck" class="fretboard" aria-label="指板">
    <div class="fretboard__bar">
      <div class="flex gap-1" role="group" aria-label="指板显示">
        <button v-for="l in LAYERS" :key="l.value" type="button" class="chip chip--sm" :aria-pressed="has(l.value)" @click="layers = toggle(layers, l.value)">
          <i class="fretboard__key" :class="`is-${l.value}`" aria-hidden="true" />{{ l.label }}
        </button>
      </div>
      <RSegmented v-model="naming" :options="[...NAMINGS]" label="音的写法" size="sm" />
      <div v-if="stringed.length > 1" class="flex flex-wrap gap-1" role="group" aria-label="指板声部">
        <button v-for="t in stringed" :key="t.index" type="button" class="chip chip--sm" :aria-pressed="t === track" @click="picked = t.index">
          {{ t.name || `音轨 ${t.index + 1}` }}
        </button>
      </div>
      <span class="num ml-auto text-xs text-text-3">
        <template v-if="has('hand') && live.hands.length">{{ live.hands.map(h => h.low).join(' → ') }} 把位</template>
        <template v-if="neck.capo"> · 变调夹 {{ neck.capo }} 品</template>
      </span>
    </div>
    <div ref="scroller" class="fretboard__scroll">
      <svg :viewBox="`0 0 ${width} ${bottom + 34}`" :style="{ maxWidth: `${width * 1.15}px` }" aria-hidden="true">
        <template v-if="has('hand')">
          <rect
            v-for="h in live.hands" :key="`h${h.soon}`" class="hand" :class="{ 'is-soon': h.soon }" v-bind="handBox(h)"
            :y="TOP - 14" :height="bottom - TOP + 28" rx="6"
          />
        </template>
        <!-- 滑弦、推弦时每帧重画，不动的几层用 v-memo 跳过 -->
        <g v-memo="[cell, frets, bottom]" class="inlay">
          <template v-for="f in INLAYS.filter(f => f <= frets)" :key="f">
            <template v-if="f % 12 === 0">
              <circle :cx="middle(f)" :cy="(TOP + bottom) / 2 - GAP" r="4" />
              <circle :cx="middle(f)" :cy="(TOP + bottom) / 2 + GAP" r="4" />
            </template>
            <circle v-else :cx="middle(f)" :cy="(TOP + bottom) / 2" r="4" />
          </template>
        </g>
        <g v-memo="[cell, frets, bottom]">
          <line v-for="f in frets" :key="f" class="fret" :x1="LEFT + f * cell" :x2="LEFT + f * cell" :y1="TOP" :y2="bottom" />
          <line class="nut" :x1="LEFT" :x2="LEFT" :y1="TOP - 1" :y2="bottom + 1" />
        </g>
        <path
          v-for="s in strings" :key="`s${s}`" class="string" :class="{ 'is-ringing': ringing.has(s) }" :d="stringPath(s)"
          :stroke-width="0.8 + (s - 1) * 0.25 + (ringing.has(s) ? 1.5 : 0)"
        />
        <g v-memo="[neck, key]">
          <text v-for="s in strings" :key="`o${s}`" class="label" x="12" :y="y(s)">{{ noteName(pitchAt({ string: s, fret: 0 }), key, 'letter') }}</text>
          <text v-for="f in frets" :key="`n${f}`" class="label" :x="middle(f)" :y="bottom + 24">{{ f }}</text>
        </g>

        <defs>
          <marker id="fretboard-arrow" viewBox="0 0 8 8" refX="6" refY="4" markerWidth="4" markerHeight="4" orient="auto">
            <path d="M0 0L8 4L0 8Z" class="arrow" />
          </marker>
        </defs>

        <g v-if="has('all')" v-memo="[all, key, naming]">
          <g v-for="n in all" :key="spot(n)" class="note is-all" :transform="`translate(${x(n.fret)} ${y(n.string)})`">
            <rect v-bind="pill(9, nameInAll(n))" /><text>{{ nameInAll(n) }}</text>
          </g>
        </g>
        <path v-for="l in links" :key="l.key" class="link" :class="{ 'is-soon': l.soon }" :d="l.d" marker-end="url(#fretboard-arrow)" />
        <g v-for="d in dots" :key="d.key" class="note" :class="d.look" :transform="d.at">
          <rect v-bind="pill(d.r, d.name)" :class="{ struck: d.struck }" /><text>{{ d.name }}</text>
          <text v-if="d.marks" class="mark" :class="{ 'is-left': d.side < 0 }" :x="d.side * 11" y="-12">{{ d.marks }}</text>
        </g>
      </svg>
    </div>
  </section>
</template>

<style scoped>
/* 粘在面板底边。page-body 底下留的 2rem 抵掉，滚到底时也贴着边 */
.fretboard {
  position: sticky;
  bottom: 0;
  z-index: 1;
  padding: 0.5rem var(--page-pad) 0.25rem;
  margin: 0 calc(-1 * var(--page-pad)) -2rem;
  background: var(--surface);
  border-top: 1px solid var(--line);
}

.fretboard__bar {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem 1rem;
  align-items: center;
}

.fretboard__key {
  display: inline-block;
  width: 0.5rem;
  height: 0.5rem;
  margin-right: 0.375rem;
  border-radius: 50%;
}

.fretboard__key.is-all {
  background: var(--line-3);
}

.fretboard__key.is-hand {
  border: 1.5px solid var(--now);
}

.fretboard__key.is-now {
  background: var(--now);
}

/* 窄屏上品格太小看不清：保持大小，横着滚 */
.fretboard__scroll {
  overflow-x: auto;
}

svg {
  display: block;
  width: 100%;
  min-width: 40rem;
  margin: 0 auto;
  user-select: none;
}

.fret {
  stroke: var(--line-2);
  stroke-width: 1.5;
}

.nut {
  stroke: var(--text-3);
  stroke-width: 4;
}

.string {
  fill: none;
  stroke-linejoin: round;
  stroke: var(--line-3);
}

.string.is-ringing {
  stroke: var(--now);
}

/* 手管的那几品；快换把时虚线框出要去的地方 */
.hand {
  fill: var(--now);
  fill-opacity: 0.1;
}

.hand.is-soon {
  fill: none;
  stroke: var(--now);
  stroke-dasharray: 5 4;
  stroke-opacity: 0.7;
}

.inlay {
  fill: var(--line-2);
}

text {
  font-size: 11px;
  text-anchor: middle;
  dominant-baseline: central;
}

.label {
  font-variant-numeric: tabular-nums;
  fill: var(--text-3);
}

.is-all rect {
  fill: var(--surface-4);
}

.is-all text {
  fill: var(--text-3);
}

.is-coming rect {
  fill: var(--surface);
  stroke: var(--now);
  stroke-width: 1.25;
  stroke-opacity: 0.6;
}

.is-coming text {
  fill: var(--text-2);
}

/* 马上要弹的一个（或一个和弦） */
.is-next rect {
  stroke-width: 2.5;
  stroke-opacity: 1;
}

.is-next text {
  font-weight: 600;
  fill: var(--text);
}

.is-now rect {
  fill: var(--now);
}

.is-now text {
  font-size: 12.5px;
  font-weight: 600;
  fill: var(--surface);
}

/* 闷音没有音高，画个叉 */
.is-dead text:not(.mark) {
  font-size: 16px;
  font-weight: 600;
}

.link {
  fill: none;
  stroke: var(--now);
  stroke-width: 2.5;
}

.link.is-soon {
  stroke-opacity: 0.6;
}

.arrow {
  fill: var(--now);
}

/* 描一圈底色，压在连线上也看得清 */
.note .mark {
  font-size: 10px;
  font-weight: 600;
  fill: var(--now);
  stroke: var(--surface);
  stroke-width: 4;
  paint-order: stroke;
  text-anchor: start;
}

.note .mark.is-left {
  text-anchor: end;
}

/* 同一个音连着弹几下也看得出来 */
@media (prefers-reduced-motion: no-preference) {
  .struck {
    animation: struck var(--duration-base) var(--ease);
  }
}

@keyframes struck {
  from {
    scale: 1.36;
  }
}
</style>
