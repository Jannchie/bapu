import * as alphaTab from '@coderline/alphatab'
import { ref, shallowReactive } from 'vue'

/**
 * 移位：把一轨升降八度，或者音高不变、换个把位弹。直接改 alphaTab 的谱（弦、品、颤音的音高），
 * 谱面、合成器、指板图、导出的 .gp 都从同一份谱来，跟着一起变。原来的写法留着，随时能换回去。
 *
 * 指法用动态规划重排，做法和后端 tab.py 一样：给每个音（和弦）枚举能按的「弦 + 品」，
 * 状态是「按法 + 左手把位 h」（手指管 h..h+3 品），找换把最少的一条路。另外：
 * 击勾弦、滑音、延音线的两头要在同一根弦上；推弦、滑音不排到空弦；自然泛音、闷音留在原处。
 */

type Track = alphaTab.model.Track
type Staff = alphaTab.model.Staff
type Note = alphaTab.model.Note
type Beat = alphaTab.model.Beat

export type Octave = -1 | 0 | 1
/** 把位：keep 是谱上原来的，数字是食指按第几品 */
export type Place = 'keep' | 'low' | 'mid' | 'high' | number
export interface Shift { octave: Octave; place: Place }
export const UNSHIFTED: Shift = { octave: 0, place: 'keep' }
export const isShifted = (s: Shift) => s.octave !== 0 || s.place !== 'keep'

/** 移了八度以后，一个音该响什么音高。at 是它在谱上的位置（第几小节、小节内第几拍），没量化的音没有 */
export type PitchShift = (pitch: number, at?: { bar: number; beat: number }) => number

export interface ShiftResult {
  /** 做不到的地方，谱上用颜色标出来：移了就超出指板、留在原来八度的音有几个 */
  kept: number
  /** 两头没法在同一根弦上的击勾弦、滑音 */
  broken: number
  /** 声音不从谱上来的（扒出来的声部）照它换音高，和谱一致。没移八度就没有 */
  sound?: PitchShift
}
/** 第几小节、小节内第几 tick（一拍 960） */
const spotKey = (bar: number, tick: number) => `${bar}:${Math.round(tick)}`

/** 食指停在哪几品算这个把位 */
const PLACES = { low: [1, 4], mid: [5, 9], high: [10, 15] } as const
const rangeOf = (p: Place): readonly [number, number] | null => (p === 'keep' ? null : typeof p === 'number' ? [p, p] : PLACES[p])

const MAX_FRET = 22
/** 不扩指时手指管 h..h+HAND 品；同时按的音最多跨 MAX_SPAN 品 */
const HAND = 3
const MAX_SPAN = 4
/** 每个把位最多留几种按法 */
const PER_POSITION = 4

const W_POSITION = 0.005
const W_SPAN = 0.3
const W_STRETCH = 1
const W_CROSSED = 1.5
const W_MOVE = 0.4
const W_SHIFT = 0.5
/** 离要求的把位每差一品 */
const W_AWAY = 0.7
/** 手在 5 把位以上时用空弦：没指定把位、指定了把位 */
const W_FAR_OPEN = [0.3, 1.2]
/** 延音线、连奏两头不在一根弦上；同一个音换了弦；抢了还在响的弦 */
const W_TIE = 30
const W_LINK = 8
const W_HOP = 0.5
const W_RINGING = 3

const { HarmonicType, NoteSubElement, SlideInType, SlideOutType } = alphaTab.model
/** 不认识的指法标记。alphaTab 的 Fingers.Unknown */
const NO_FINGER = -2

/** 标做不到的地方，深浅两种纸上都看得清 */
export const MARK = '#d98200'

interface Original { note: Note; string: number; fret: number; trill: number; left: Note['leftHandFinger']; style: Note['style'] }
/** 原来的写法，每条谱表第一次移位时记下 */
const originals = new WeakMap<Staff, Original[]>()

const notesOf = (staff: Staff) => staff.bars.flatMap(b => b.voices.flatMap(v => v.beats.flatMap(x => x.notes))).filter(n => n.isStringed)

/** 移位后音高的范围（包括头尾）：空弦最低音到最高品 */
const rangeOfStaff = (staff: Staff): [low: number, high: number] =>
  [Math.min(...staff.tuning) + staff.capo, Math.max(...staff.tuning) + staff.capo + highestFret(staff)]
function highestFret(staff: Staff) {
  const original = originals.get(staff)?.map(o => o.fret) ?? notesOf(staff).map(n => n.fret)
  return original.reduce((a, b) => Math.max(a, b), MAX_FRET - staff.capo)
}

/** 这一弦这一品 */
interface Spot { string: number; fret: number }
/** 要按的一个音。pin：只能在这个位置 */
interface Press { pitch: number; pin: Spot | null; fretted: boolean; dead: boolean }
interface Hold {
  /** 和 Slot.notes 一一对应 */
  spots: Spot[]
  cost: number
  /** 手可以停的把位 */
  hands: [low: number, high: number]
}
interface Slot {
  start: number
  end: number
  notes: Note[]
  voices: Set<number>
  holds: Hold[]
}

/** 各轨改过几次。谱是原地改的，对象没换：照着谱算的东西（指板图）读它，才知道要重算 */
const revisions = shallowReactive(new WeakMap<Track, number>())
export const revisionOf = (track: Track) => revisions.get(track) ?? 0

/** 一轨照 shift 重排。每次都从原来的写法算起 */
function applyShift(track: Track, shift: Shift): ShiftResult {
  const result: ShiftResult = { kept: 0, broken: 0 }
  const keptAt = new Set<string>()
  for (const staff of track.staves) {
    if (!staff.isStringed || staff.isPercussion) continue
    const known = originals.get(staff)
    if (known) restore(known)
    else if (!isShifted(shift)) continue
    else originals.set(staff, notesOf(staff).map(n => ({ note: n, string: n.string, fret: n.fret, trill: n.trillValue, left: n.leftHandFinger, style: n.style })))
    if (isShifted(shift)) arrange(staff, shift, result, keptAt)
    refresh(staff)
  }
  const staff = track.staves.find(s => s.isStringed)
  if (shift.octave && staff) {
    const [low, high] = rangeOfStaff(staff)
    result.sound = (pitch, at) => {
      const to = pitch + shift.octave * 12
      return (at ? keptAt.has(spotKey(at.bar, at.beat * 960)) : to < low || to > high) ? pitch : to
    }
  }
  revisions.set(track, revisionOf(track) + 1)
  return result
}

function restore(list: Original[]) {
  for (const { note, string, fret, trill, left, style } of list) {
    note.string = string
    note.fret = fret
    note.trillValue = trill
    note.leftHandFinger = left
    note.style = style
  }
}

/** 弦、品变了以后，把 alphaTab 按弦查音的表和每拍的最高、最低音重算一遍 */
function refresh(staff: Staff) {
  for (const bar of staff.bars) for (const voice of bar.voices) for (const beat of voice.beats) {
    if (!beat.notes.length) continue
    beat.noteStringLookup.clear()
    beat.noteValueLookup.clear()
    for (const n of beat.notes) {
      beat.noteStringLookup.set(n.string, n)
      beat.noteValueLookup.set(n.realValue, n)
    }
    const visible = beat.notes.filter(n => n.isVisible)
    const pick = (better: (a: Note, b: Note) => boolean) => visible.reduce<Note | null>((a, b) => (a && !better(b, a) ? a : b), null)
    beat.minNote = pick((a, b) => a.realValue < b.realValue)
    beat.maxNote = pick((a, b) => a.realValue > b.realValue)
    beat.minStringNote = pick((a, b) => a.string < b.string)
    beat.maxStringNote = pick((a, b) => a.string > b.string)
  }
}

/** 音位钉死、不参与重排的：自然泛音只在那一品有，闷音没有音高 */
const isPinned = (n: Note) => n.isDead || n.harmonicType === HarmonicType.Natural
/** 要按着弦才做得出来的 */
const needsFret = (n: Note) =>
  n.hasBend || !!n.bendOrigin || n.slideInType !== SlideInType.None || n.slideOutType !== SlideOutType.None || !!n.slideOrigin

/** 要和它在同一根弦上的下一个音。原谱上就跨弦的（点弦）不算 */
function linksOf(n: Note): { to: Note; tie: boolean }[] {
  const links: { to: Note; tie: boolean }[] = []
  if (n.tieDestination) links.push({ to: n.tieDestination, tie: true })
  for (const to of [n.hammerPullDestination, n.slideTarget]) if (to && to.string === n.string) links.push({ to, tie: false })
  return links
}

/** 重排一条谱表，做不到的记进 result 和 keptAt（留在原来八度的音在哪，spotKey） */
function arrange(staff: Staff, { octave, place }: Shift, result: ShiftResult, keptAt: Set<string>) {
  const tuning = (string: number) => staff.tuning[staff.tuning.length - string]
  const maxFret = highestFret(staff)
  const slots = slotsOf(staff)
  const notes = slots.flatMap(s => s.notes)
  const links = new Map(notes.map(n => [n, linksOf(n)]))
  const from = new Map(notes.map((n): [Note, Spot] => [n, { string: n.string, fret: n.fret }]))
  const range = rangeOf(place)

  // 连着的音（延音线、连奏）要移一起移，不然中间会跳一个八度
  const chain = new Map<Note, Note[]>()
  for (const n of notes) for (const { to } of links.get(n)!) {
    const a = chain.get(n) ?? [n]
    const b = chain.get(to) ?? [to]
    if (a === b) continue
    a.push(...b)
    for (const m of a) chain.set(m, a)
  }
  const kept = new Set<Note>()
  const keep = (n: Note) => (chain.get(n) ?? [n]).forEach(m => kept.add(m))
  const pitch = (n: Note) => tuning(from.get(n)!.string) + from.get(n)!.fret + (kept.has(n) ? 0 : octave * 12)
  if (octave) {
    const low = Math.min(...staff.tuning)
    const high = Math.max(...staff.tuning) + maxFret
    for (const n of notes) if (n.harmonicType === HarmonicType.Natural || (!n.isDead && (pitch(n) < low || pitch(n) > high))) keep(n)
  }

  const memo = new Map<string, Hold[]>()
  const holdsOf = (slot: Slot): Hold[] => {
    const presses = slot.notes.map((n): Press => ({ pitch: pitch(n), pin: isPinned(n) ? from.get(n)! : null, fretted: needsFret(n), dead: n.isDead }))
    const key = JSON.stringify(presses)
    let holds = memo.get(key)
    if (!holds) {
      holds = enumerate(presses, staff.tuning, maxFret)
      memo.set(key, holds)
    }
    // 原来的按法（整体移八度就是同一根弦上高、低 12 品）总算一种，原谱跨得很大的和弦也就一定排得下
    const same = slot.notes.map(n => {
      const s = from.get(n)!
      return { string: s.string, fret: isPinned(n) || kept.has(n) ? s.fret : s.fret + octave * 12 }
    })
    if (same.some((s, i) => s.fret < 0 || s.fret > maxFret || (!s.fret && octave && presses[i].fretted))) return holds
    if (holds.some(h => h.spots.every((s, i) => s.string === same[i].string && s.fret === same[i].fret))) return holds
    return [...holds, holdOf(same, presses)]
  }
  // 移完按不出来的和弦整个留在原来的八度；连着它的音也跟着留，所以要重算到没有新的为止
  for (;;) {
    for (const slot of slots) slot.holds = holdsOf(slot)
    const stuck = slots.filter(s => !s.holds.length)
    if (!stuck.length) break
    for (const s of stuck) s.notes.forEach(keep)
  }

  const chosen = solve(slots, links, range)
  slots.forEach((slot, k) => slot.notes.forEach((n, i) => {
    const { string, fret } = slot.holds[chosen[k]].spots[i]
    const was = from.get(n)!
    if (string !== was.string || fret !== was.fret) n.leftHandFinger = NO_FINGER as Note['leftHandFinger']
    n.string = string
    n.fret = fret
    if (n.isTrill && !kept.has(n)) n.trillValue += octave * 12
  }))
  // 几个声部叠着时延音线两头中间隔着别的音，动态规划管不到：弦空着就补成一样
  for (const n of notes) {
    const to = n.tieDestination
    if (to && to.string !== n.string && pitch(to) === pitch(n) && !to.beat.notes.some(m => m !== to && m.string === n.string)) {
      to.string = n.string
      to.fret = n.fret
    }
  }

  const broken = notes.filter(n => links.get(n)!.some(l => l.to.string !== n.string))
  const stayed = octave ? [...kept].filter(n => !n.isDead) : []
  for (const n of [...broken, ...stayed]) mark(n)
  for (const n of stayed) keptAt.add(spotKey(n.beat.voice.bar.index, n.beat.playbackStart))
  result.kept += stayed.filter(n => !n.isTieDestination).length
  result.broken += broken.length
}

function mark(n: Note) {
  const style = new alphaTab.model.NoteStyle()
  const color = alphaTab.model.Color.fromJson(MARK)
  for (const e of [NoteSubElement.GuitarTabFretNumber, NoteSubElement.NumberedNumber, NoteSubElement.StandardNotationNoteHead]) style.colors.set(e, color)
  n.style = style
}

/** 按弹的先后排：同一时刻几个声部的音合成一下 */
function slotsOf(staff: Staff): Slot[] {
  const slots: Slot[] = []
  let offset = 0
  for (const bar of staff.bars) {
    const beats: { beat: Beat; voice: number; start: number }[] = []
    bar.voices.forEach((v, voice) => v.beats.forEach(beat => {
      if (beat.notes.some(n => n.isStringed)) beats.push({ beat, voice, start: beat.playbackStart })
    }))
    if (bar.voices.length > 1) beats.sort((a, b) => a.start - b.start)
    let open: Slot | null = null
    for (const { beat, voice, start } of beats) {
      const at = offset + start
      const notes = beat.notes.filter(n => n.isStringed)
      const used = new Set(open?.notes.map(n => n.string))
      if (open && open.start === at && !open.voices.has(voice) && !notes.some(n => used.has(n.string))) {
        open.notes.push(...notes)
        open.voices.add(voice)
        open.end = Math.max(open.end, at + beat.playbackDuration)
        continue
      }
      open = { start: at, end: at + beat.playbackDuration, notes, voices: new Set([voice]), holds: [] }
      slots.push(open)
    }
    offset += bar.masterBar.calculateDuration()
  }
  return slots
}

function holdOf(spots: Spot[], presses: Press[]): Hold {
  const frets = spots.filter((s, i) => s.fret > 0 && !presses[i].dead).map(s => s.fret)
  if (!frets.length) return { spots, cost: 0, hands: [1, MAX_FRET - HAND] }
  const low = Math.min(...frets)
  const high = Math.max(...frets)
  const span = high - low
  let crossed = 0
  for (let i = 0; i < spots.length; i++) for (let j = 0; j < i; j++) {
    if (!presses[i].dead && !presses[j].dead && (presses[i].pitch - presses[j].pitch) * (spots[i].string - spots[j].string) < 0) crossed++
  }
  const cost = W_SPAN * span + (span > HAND ? W_STRETCH : 0) + W_CROSSED * crossed
  return { spots, cost, hands: span <= HAND ? [Math.max(1, high - HAND), low] : [low, low] }
}

/** 一下里的几个音所有能按的组合，每个把位留代价最小的几种 */
function enumerate(presses: Press[], tuning: number[], maxFret: number): Hold[] {
  const found: Hold[] = []
  const spots: Spot[] = []
  const used = new Set(presses.flatMap(p => (p.pin ? [p.pin.string] : [])))
  const place = (i: number, low: number, high: number) => {
    if (i === presses.length) return void found.push(holdOf([...spots], presses))
    const { pitch, pin, fretted } = presses[i]
    if (pin) {
      spots[i] = pin
      place(i + 1, low, high)
      return
    }
    for (let string = 1; string <= tuning.length; string++) {
      const fret = pitch - tuning[tuning.length - string]
      if (used.has(string) || fret < (fretted ? 1 : 0) || fret > maxFret) continue
      const [a, b] = fret ? [Math.min(low, fret), Math.max(high, fret)] : [low, high]
      if (b - a > MAX_SPAN) continue
      used.add(string)
      spots[i] = { string, fret }
      place(i + 1, a, b)
      used.delete(string)
    }
  }
  place(0, Infinity, -Infinity)
  const count = new Map<number, number>()
  return found.sort((a, b) => a.cost - b.cost).filter(h => {
    const n = count.get(h.hands[1]) ?? 0
    count.set(h.hands[1], n + 1)
    return n < PER_POSITION
  })
}

/** 每一下选哪种按法（holds 的下标） */
function solve(slots: Slot[], links: Map<Note, { to: Note; tie: boolean }[]>, range: readonly [number, number] | null): number[] {
  interface State { hold: number; hand: number; total: number; from: number }
  const columns: State[][] = []
  slots.forEach((slot, k) => {
    // 点弦的高把位音是右手点的，左手不用过去
    const tapped = slot.notes[0].beat.tap
    const states: State[] = []
    slot.holds.forEach((h, hold) => {
      const open = h.spots.filter((s, i) => !s.fret && !isPinned(slot.notes[i])).length
      const [low, high] = tapped ? [1, MAX_FRET - HAND] : h.hands
      for (let hand = low; hand <= high; hand++) {
        let cost = h.cost + W_POSITION * hand
        if (open && hand >= 5) cost += open * W_FAR_OPEN[range ? 1 : 0]
        if (range) cost += W_AWAY * Math.max(0, range[0] - hand, hand - range[1])
        states.push({ hold, hand, total: cost, from: -1 })
      }
    })
    if (k) {
      const prev = slots[k - 1]
      const join = joints(prev, slot, links)
      const ease = slot.start - prev.end >= 960 ? 0.5 : 1
      const before = columns[k - 1]
      for (const s of states) {
        let best = Infinity
        for (let i = 0; i < before.length; i++) {
          const p = before[i]
          const move = Math.abs(p.hand - s.hand)
          const cost = p.total + join[p.hold][s.hold] + (move ? (W_MOVE * move + W_SHIFT) * ease : 0)
          if (cost < best) {
            best = cost
            s.from = i
          }
        }
        s.total += best
      }
    }
    columns.push(states)
  })
  const chosen: number[] = []
  let at = columns.length ? columns.at(-1)!.reduce((b, s, i, all) => (s.total < all[b].total ? i : b), 0) : 0
  for (let k = columns.length - 1; k >= 0; k--) {
    chosen[k] = columns[k][at].hold
    at = columns[k][at].from
  }
  return chosen
}

/** 前后两下各选一种按法时接得上接不上：[前一下的按法][这一下的按法] */
function joints(prev: Slot, slot: Slot, links: Map<Note, { to: Note; tie: boolean }[]>): number[][] {
  const pairs: { i: number; j: number; cost: number }[] = []
  prev.notes.forEach((n, i) => {
    for (const { to, tie } of links.get(n)!) {
      const j = slot.notes.indexOf(to)
      if (j >= 0) pairs.push({ i, j, cost: tie ? W_TIE : W_LINK })
    }
  })
  const single = prev.notes.length === 1 && slot.notes.length === 1 && !pairs.length
    && prev.notes[0].string === slot.notes[0].string && prev.notes[0].fret === slot.notes[0].fret
  // 另一个声部的长音还在响
  const ringing = prev.end > slot.start ? prev.notes.flatMap((n, i) => (prev.start + n.beat.playbackDuration > slot.start && !links.get(n)!.some(l => slot.notes.includes(l.to)) ? [i] : [])) : []
  return prev.holds.map(p => slot.holds.map(h => {
    let cost = 0
    for (const { i, j, cost: c } of pairs) if (p.spots[i].string !== h.spots[j].string) cost += c
    if (single && p.spots[0].string !== h.spots[0].string) cost += W_HOP
    for (const i of ringing) if (h.spots.some(s => s.string === p.spots[i].string)) cost += W_RINGING
    return cost
  }))
}

function saved(id: string): Record<string, Shift> {
  try {
    return JSON.parse(localStorage.getItem(`bapu.shift.${id}`) ?? '{}')
  } catch {
    return {}
  }
}

/** 按短名认一轨，重新编排后轨多了少了也对得上。没有短名或者重名的按第几轨 */
function keyOf(t: Track): string {
  const name = t.shortName
  return name && t.score.tracks.filter(x => x.shortName === name).length === 1 ? name : String(t.index)
}

/** 一首歌各轨的移位，按歌记住 */
export function useShifts(id: string) {
  const shifts = ref(saved(id))
  const results = ref<Record<string, ShiftResult>>({})

  const shiftOf = (t: Track): Shift => shifts.value[keyOf(t)] ?? UNSHIFTED
  /** 换一种移位，返回八度变了没有（变了声音才要重装） */
  function set(t: Track, shift: Shift): boolean {
    const { octave } = shiftOf(t)
    const { [keyOf(t)]: _, ...rest } = shifts.value
    shifts.value = isShifted(shift) ? { ...rest, [keyOf(t)]: shift } : rest
    if (Object.keys(shifts.value).length) localStorage.setItem(`bapu.shift.${id}`, JSON.stringify(shifts.value))
    else localStorage.removeItem(`bapu.shift.${id}`)
    apply(t)
    return octave !== shift.octave
  }
  /** 把谱改成现在的设置。as：先按别的来，不动记住的设置 */
  function apply(t: Track, as = shiftOf(t)) {
    results.value = { ...results.value, [keyOf(t)]: applyShift(t, as) }
  }
  return { shiftOf, set, apply, resultOf: (t: Track): ShiftResult | undefined => results.value[keyOf(t)] }
}
export type Shifts = ReturnType<typeof useShifts>
