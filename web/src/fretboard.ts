import * as alphaTab from '@coderline/alphatab'
import { ref, watch } from 'vue'

/** 指板图（Fretboard.vue）的数据和开关。扒出来的谱（ScoreView）和打开的吉他谱（GpView）共用 */

/** 播放到了哪里 */
export interface Position {
  /** 谱上第几小节、小节内第几 tick（alphaTab 的，一拍 960） */
  bar: number
  tick: number
  /** 从这一小节起，按演奏顺序（算上反复）接下来的几小节 */
  ahead: number[]
}

const mod12 = (n: number) => ((n % 12) + 12) % 12

export const isStringed = (track: alphaTab.model.Track) => track.staves.some(s => s.isStringed)

export interface FretNote {
  id: number
  /** 小节内的起止 tick */
  start: number
  end: number
  /** 第几弦，1 是最细的 */
  string: number
  fret: number
  /** 延音线连过来的：手已经按着，不用再弹 */
  held: boolean
  /** 这一小节的调号，见 Neck.keys */
  key: number
  /** 谱上指定的升降写法（升几个半音），没指定时按调号来 */
  accidental?: number
  /** 弹它时手在哪个把位（Neck.hands 的下标） */
  hand: number
  /** 从更高的品勾下来的 */
  pulled: boolean
  /** 从前一个音滑过来的，没有重新拨弦 */
  slid: boolean
  /** 闷音（谱上的 X）：没有音高，谱上也没写品，fret 是左手当时所在的品 */
  dead: boolean
  /** 怎么弹出来的、带什么技巧，标在音旁边 */
  marks: string[]
  /** 泛音比按着的品高几个半音，不是泛音是 0 */
  harmonic: number
  vibrato: boolean
  /** 颤音和哪一品来回交替 */
  trill?: number
  /** 推弦的曲线：at 是在这个音里走了几成，by 是高了几个半音 */
  bend?: { at: number; by: number }[]
  /** 从这个音不重新拨弦、或滑着去的下一个音的品（同一根弦） */
  to?: { fret: number; slide: boolean }
  /** 滑入从哪边来、滑出往哪边去：1 高把位，-1 低把位 */
  slideIn?: 1 | -1
  slideOut?: 1 | -1
}

export interface Neck {
  /** 各弦空弦的音高，1 弦在前 */
  tuning: number[]
  capo: number
  bars: FretNote[][]
  /** 各小节的调号：几个升号，降号是负数。小调和关系大调一样，简谱的 1 也是这么定的 */
  keys: number[]
  /** 各小节多长（tick） */
  lengths: number[]
  hands: Hand[]
}

/** 手停在一个地方不用移动就能弹完的一段：按弦的最低、最高品。全是空弦时都是 0 */
export interface Hand {
  low: number
  high: number
}

const { BendType, HarmonicType, NoteAccidentalMode, SlideInType, SlideOutType, VibratoType } = alphaTab.model

/** 推弦的幅度：alphaTab 以四分之一音为单位 */
const BENDS: Record<number, string> = { 1: '¼', 2: '半音', 3: '¾', 4: '全音', 6: '1½' }

const hasVibrato = (n: alphaTab.model.Note) => n.vibrato !== VibratoType.None || n.beat.vibrato !== VibratoType.None

function marksOf(n: alphaTab.model.Note): string[] {
  if (n.isDead) return []
  const marks: string[] = []
  const from = n.hammerPullOrigin
  if (from) marks.push(n.fret > from.fret ? '击' : '勾')
  else if (n.slideOrigin || n.slideInType !== SlideInType.None) marks.push('滑')
  if (n.isLeftHandTapped || n.beat.tap) marks.push('点')
  // Hold 是延音线带过来的推弦，不用再推
  if (n.hasBend && n.bendType !== BendType.Hold) {
    const by = n.maxBendPoint?.value ?? 0
    marks.push(`推${BENDS[by] ?? ''}`)
  }
  if (hasVibrato(n)) marks.push('揉')
  if (n.isTrill) marks.push('颤音')
  if (n.harmonicType !== HarmonicType.None) marks.push('泛')
  if (n.isPalmMute) marks.push('掌闷')
  return marks
}

const SLIDE_IN: Partial<Record<alphaTab.model.SlideInType, 1 | -1>> = {
  [SlideInType.IntoFromBelow]: -1,
  [SlideInType.IntoFromAbove]: 1,
}
const SLIDE_OUT: Partial<Record<alphaTab.model.SlideOutType, 1 | -1>> = {
  [SlideOutType.OutUp]: 1,
  [SlideOutType.OutDown]: -1,
  [SlideOutType.PickSlideUp]: 1,
  [SlideOutType.PickSlideDown]: -1,
}

const FORCED: Partial<Record<alphaTab.model.NoteAccidentalMode, number>> = {
  [NoteAccidentalMode.ForceDoubleFlat]: -2,
  [NoteAccidentalMode.ForceFlat]: -1,
  [NoteAccidentalMode.ForceNatural]: 0,
  [NoteAccidentalMode.ForceSharp]: 1,
  [NoteAccidentalMode.ForceDoubleSharp]: 2,
}

/** 推弦的曲线。推上去后用延音线延续的音自己没有曲线，弦仍停在推到的高度 */
function bendOf(n: alphaTab.model.Note): FretNote['bend'] {
  if (n.hasBend) return n.bendPoints!.map(p => ({ at: p.offset / 60, by: p.value / 2 }))
  const by = n.isTieDestination && n.tieOrigin ? bendOf(n.tieOrigin)?.at(-1)?.by : 0
  return by ? [{ at: 0, by }] : undefined
}

/** 移调记谱的轨，谱上的调号换成实际响的调；其他轨原样 */
function soundingKey(key: number, transposition: number): number {
  if (transposition % 12 === 0) return key
  const tonic = mod12(key * 7 + transposition)
  return [0, 1, -1, 2, -2, 3, -3, 4, -4, 5, -5, 6].find(k => mod12(k * 7) === tonic)!
}

/** 一轨在指板上的全部音，按小节分好。没有弦的轨是 null */
export function neckOf(track: alphaTab.model.Track): Neck | null {
  const staff = track.staves.find(s => s.isStringed)
  if (!staff) return null
  const strings = staff.tuning.length
  let id = 0
  const keys = staff.bars.map(b => soundingKey(b.keySignature, staff.displayTranspositionPitch))
  const bars = staff.bars.map((bar, i) => {
    const notes: FretNote[] = []
    for (const voice of bar.voices) {
      for (const beat of voice.beats) {
        for (const n of beat.notes) {
          if (!n.isStringed) continue
          const to = n.hammerPullDestination ?? n.slideTarget
          notes.push({
            id: id++,
            start: beat.playbackStart,
            end: beat.playbackStart + beat.playbackDuration,
            string: strings - n.string + 1, // alphaTab 从最粗的弦数起
            fret: n.fret,
            held: n.isTieDestination,
            key: keys[i],
            accidental: FORCED[n.accidentalMode],
            hand: 0,
            pulled: !!n.hammerPullOrigin && n.fret <= n.hammerPullOrigin.fret,
            slid: n.slideOrigin?.slideOutType === SlideOutType.Legato,
            dead: n.isDead,
            marks: marksOf(n),
            harmonic: n.realValue - n.realValueWithoutHarmonic,
            vibrato: hasVibrato(n),
            trill: n.isTrill ? n.trillFret : undefined,
            bend: bendOf(n),
            to: to ? { fret: to.fret, slide: !n.hammerPullDestination } : undefined,
            slideIn: SLIDE_IN[n.slideInType],
            slideOut: SLIDE_OUT[n.slideOutType],
          })
        }
      }
    }
    return notes.sort((a, b) => a.start - b.start)
  })
  // 闷音画在手所在的位置：前一个按弦的音那里，曲子开头就是闷音时看后面第一个
  const flat = bars.flat()
  let hand = flat.find(n => !n.dead && n.fret)?.fret ?? 0
  for (const n of flat) {
    if (n.dead) n.fret ||= hand
    else if (n.fret) hand = n.fret
  }
  const masters = staff.bars.map(b => b.masterBar)
  const lengths = masters.map(m => m.calculateDuration())
  const hands = splitHands(bars, lengths, masters.map(m => m.isSectionStart))
  return { tuning: staff.tuning, capo: staff.capo, bars, keys, lengths, hands }
}

/** 一只手最多跨几品：四指各管一品是 3，伸一下是 4 */
const REACH = 4
/** 空这么久（tick）就算换了一句 */
const BREATH = 960
/** 一段最长 4 个四四拍小节，不然手一直不动的曲子整首连成一段 */
const LONGEST = 4 * 3840

/**
 * 按把位分段，把每个音的 hand 填好。先在乐句之间（休止、长音、段落记号）断开，
 * 句子里面用动态规划找换把最少的分法；换把的地方优先选在滑弦和小停顿上，能不伸指就不伸
 */
function splitHands(bars: FretNote[][], lengths: number[], sections: boolean[]): Hand[] {
  interface Unit { at: number; end: number; low: number; high: number; notes: FretNote[]; fresh: boolean; ease: number }
  const units: Unit[] = []
  const slides = new Set<string>() // 正滑向哪根弦的哪一品
  let offset = 0
  bars.forEach((bar, i) => {
    let fresh = sections[i]
    for (const n of bar) {
      const at = offset + n.start
      let unit = units.at(-1)
      if (n.held && unit) {
        unit.end = Math.max(unit.end, offset + n.end)
        unit.notes.push(n)
        continue
      }
      if (!unit || unit.at !== at) {
        const rest = unit ? at - unit.end : 0
        const broken = !unit || fresh || rest >= BREATH || at - unit.at >= 2 * BREATH
        unit = { at, end: at, low: Infinity, high: 0, notes: [], fresh: broken, ease: rest >= BREATH / 4 ? 0.2 : 0 }
        units.push(unit)
        fresh = false
      }
      if (slides.delete(`${n.string}:${n.fret}`)) unit.ease = 0.3
      if (n.to?.slide) slides.add(`${n.string}:${n.to.fret}`)
      unit.end = Math.max(unit.end, offset + n.end)
      unit.notes.push(n)
      if (n.fret && !n.dead) {
        unit.low = Math.min(unit.low, n.fret)
        unit.high = Math.max(unit.high, n.fret)
      }
    }
    offset += lengths[i]
  })

  // best[i]：前 i 个分完的最小代价；from[i]：最后一段从哪个开始
  const best = [0]
  const from = [0]
  for (let i = 1; i <= units.length; i++) {
    let low = Infinity
    let high = 0
    best[i] = Infinity
    for (let j = i - 1; j >= 0; j--) {
      low = Math.min(low, units[j].low)
      high = Math.max(high, units[j].high)
      // 单独一个和弦跨得再大也只能是一段
      if (j < i - 1 && (high - low > REACH || units[i - 1].at - units[j].at >= LONGEST)) break
      const cost = best[j] + 1 - units[j].ease + (high - low >= REACH ? 0.35 : 0)
      if (cost < best[i]) {
        best[i] = cost
        from[i] = j
      }
      if (units[j].fresh) break
    }
  }
  const cuts: number[] = []
  for (let i = units.length; i > 0; i = from[i]) cuts.unshift(from[i])
  const hands = cuts.map((start, k): Hand => {
    const part = units.slice(start, cuts[k + 1])
    for (const u of part) for (const n of u.notes) n.hand = k
    const low = Math.min(...part.map(u => u.low))
    return { low: low === Infinity ? 0 : low, high: Math.max(...part.map(u => u.high)) }
  })
  // 换了一句，手不一定动：相邻几段合起来还在四指之内，就是同一个把位
  let same: Hand[] = []
  for (const hand of hands) {
    const fretted = [...same, hand].filter(h => h.low)
    const low = Math.min(...fretted.map(h => h.low))
    const high = Math.max(...fretted.map(h => h.high))
    if (high - low >= REACH) {
      same = [hand]
      continue
    }
    same.push(hand)
    if (hand.low) for (const h of same) Object.assign(h, { low, high })
  }
  return hands
}

/** 换把提前这么多 tick（两拍）预告；这个把位已经没有要弹的音时不等 */
const SHIFT_AHEAD = 1920

/** 某一刻指板上该显示的东西 */
export interface Moment {
  /** 正在响的音 */
  now: FretNote[]
  /** 这个把位里接下来要弹的音 */
  coming: FretNote[]
  /** coming 里开头几个是下一下就要弹的（和弦不止一个） */
  soon: number
  /** 手在的把位，快换把时后面还有要去的那个。全是空弦的一段没有 */
  hands: (Hand & { soon: boolean })[]
}

export function momentAt(neck: Neck, at: Position): Moment | null {
  const bar = neck.bars[at.bar]
  if (!bar) return null
  const now = bar.filter(n => n.start <= at.tick && at.tick < n.end)
  const stream: { n: FretNote; wait: number }[] = []
  let wait = -at.tick
  for (const i of at.ahead) {
    for (const n of neck.bars[i] ?? []) if (!n.held && wait + n.start > 0) stream.push({ n, wait: wait + n.start })
    wait += neck.lengths[i] ?? 0
  }
  const first = stream[0]?.n.hand
  const end = stream.findIndex(s => s.n.hand !== first)
  const coming = stream.slice(0, end < 0 ? undefined : end).map(s => s.n)

  const hand = now.at(-1)?.hand ?? first
  const hands: Moment['hands'] = []
  if (hand !== undefined && neck.hands[hand].low) hands.push({ ...neck.hands[hand], soon: false })
  const shift = stream.find(s => s.n.hand !== hand)
  if (shift && (shift.wait <= SHIFT_AHEAD || first !== hand)) {
    const next = neck.hands[shift.n.hand]
    if (next.low && next.low !== neck.hands[hand!].low) hands.push({ ...next, soon: true })
  }
  // 下一句还在这个把位、只是要伸得更开：框跟着放宽
  const upcoming = first === undefined ? undefined : neck.hands[first]
  if (upcoming && hands[0]?.low === upcoming.low) hands[0].high = Math.max(hands[0].high, upcoming.high)
  return { now, coming, soon: stream.filter(s => s.wait === stream[0].wait).length, hands }
}

const sameList = <T>(a: T[], b: T[], same: (x: T, y: T) => boolean = Object.is) => a.length === b.length && a.every((v, i) => same(v, b[i]))
export const sameMoment = (a: Moment, b: Moment) =>
  a.soon === b.soon && sameList(a.now, b.now) && sameList(a.coming, b.coming)
  && sameList(a.hands, b.hands, (g, h) => g.low === h.low && g.high === h.high && g.soon === h.soon)

/** 第 tick 时这个音被推高了几个半音 */
export function bendAt(n: FretNote, tick: number): number {
  if (!n.bend?.length) return 0
  const at = (tick - n.start) / (n.end - n.start || 1)
  const i = n.bend.findIndex(p => p.at > at)
  if (i < 0) return n.bend.at(-1)!.by
  const b = n.bend[i]
  const a = n.bend[i - 1] ?? b
  return a.by + ((at - a.at) / (b.at - a.at || 1)) * (b.by - a.by)
}

/** 滑入、滑出没有写从哪来到哪去，按滑这么多品画 */
const SCOOP = 2

/** 第 tick 时手指在第几品，滑的途中是小数。先按住，到音快完时才滑过去；滑入在音头上 */
export function fretAt(n: FretNote, tick: number): number {
  const length = n.end - n.start
  const away = n.to?.slide ? n.to.fret - n.fret : (n.slideOut ?? 0) * SCOOP
  const leaving = 1 - (n.end - tick) / Math.min(length * 0.6, 480)
  const arriving = 1 - (tick - n.start) / Math.min(length * 0.4, 240)
  const part = (p: number) => Math.min(1, Math.max(0, p))
  return Math.max(0, n.fret + away * part(leaving) + (n.slideIn ?? 0) * SCOOP * part(arriving))
}

/** C D E F G A B 离 C 几个半音 */
const STEPS = [0, 2, 4, 5, 7, 9, 11]
const ACCIDENTALS: Record<number, string> = { [-2]: '♭♭', [-1]: '♭', 0: '', 1: '♯', 2: '♯♯' }
/** 调号里先升、先降的顺序：F C G D A E B，倒过来是降号的 */
const SHARP_ORDER = [3, 0, 4, 1, 5, 2, 6]

/** 调号 key（升号的个数，降号是负数）里，音级 step 本身带的升降 */
function signature(key: number, step: number): number {
  const i = SHARP_ORDER.indexOf(step)
  return key > i ? 1 : -key > 6 - i ? -1 : 0
}

/**
 * 音高的音名，或简谱数字表示的唱名。升降号和 alphaTab 画的谱用同一套规则：谱上指定了写法（force）就照它，
 * 否则调内音照调号，调外音在降号调里写降、其他写升。唱名的升降是相对调号说的，G 大调的 F 是 ♭7
 */
export function noteName(pitch: number, key: number, naming: Naming, force?: number): string {
  const spellings = STEPS.map((semitone, step) => ({ step, offset: mod12(pitch - semitone + 6) - 6 }))
  const { step, offset } = spellings.find(s => s.offset === force)
    ?? spellings.find(s => s.offset === signature(key, s.step))
    ?? spellings.find(s => s.offset === 0)
    ?? spellings.find(s => s.offset === (key < 0 ? -1 : 1))!
  if (naming === 'letter') return 'CDEFGAB'[step] + ACCIDENTALS[offset]
  const tonic = key * 4 // 升一个号，主音上移五度，也就是四级
  return ACCIDENTALS[offset - signature(key, step)] + ((((step - tonic) % 7) + 7) % 7 + 1)
}

export const NAMINGS = [
  { value: 'letter', label: '音名' },
  { value: 'degree', label: '唱名' },
] as const
export type Naming = (typeof NAMINGS)[number]['value']

/** 指板图上叠的几层，都能单独关 */
export const LAYERS = [
  { value: 'all', label: '全曲' },
  { value: 'hand', label: '当前把位' },
  { value: 'now', label: '当前' },
] as const
export type Layer = (typeof LAYERS)[number]['value']

function storedLayers(): Layer[] {
  const all = LAYERS.map(l => l.value)
  const saved = localStorage.getItem('bapu.fretboardLayers')?.split(',')
  const hit = all.filter(l => saved?.includes(l))
  return hit.length ? hit : all
}

/** 开着没有、看哪几层，跨曲子记住 */
export const fretboardOn = ref(localStorage.getItem('bapu.fretboard') === '1')
export const naming = ref<Naming>((localStorage.getItem('bapu.fretboardNaming') ?? 'letter') === 'letter' ? 'letter' : 'degree')
export const layers = ref<Layer[]>(storedLayers())
watch(fretboardOn, v => localStorage.setItem('bapu.fretboard', v ? '1' : '0'))
watch(naming, v => localStorage.setItem('bapu.fretboardNaming', v))
watch(layers, v => localStorage.setItem('bapu.fretboardLayers', v.join(',')))
