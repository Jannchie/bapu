<script setup lang="ts">
import * as alphaTab from '@coderline/alphatab'
import bravuraUrl from '@coderline/alphatab/font/Bravura.woff2?url'
import { RButton } from '@roku-ui/vue'
import { scheme } from 'bapu-player/scheme'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import type { Analysis, JobOptions } from '../api'
import { barAt, now } from '../clock'
import { along, cursorPath, moveTo, TimeCursorHandler, type MasterBarBounds, type Path } from 'bapu-player/cursor'
import { engine, isMidi, type PitchShift } from '../engine'
import { fretboardOn, isStringed, type Position } from 'bapu-player/fretboard'
import { A4_WIDTH, colors, DEFAULT_FORMS, FORMS, fonts, INK, noteSize, paper, paperWidth, recolor, rhythmElsewhere, rhythmMode, saveGp, showForms, sizing, toggle, type Form } from 'bapu-player/score-look'
import { glide, scrollParent, stopGlide } from 'bapu-player/scroll'
import { isShifted, rangeOfTrack, spotKey, UNSHIFTED, useShifts, type Shift } from 'bapu-player/shift'
import Fretboard from 'bapu-player/components/Fretboard.vue'
import LayoutMenu from 'bapu-player/components/LayoutMenu.vue'
import ShiftMenu from 'bapu-player/components/ShiftMenu.vue'

/**
 * 光标按时间走：每帧按引擎时间摆（moveCursor），见 cursor.ts。小节高亮还由 alphaTab 换，换的时候告诉这边
 */
class BarCursorHandler extends TimeCursorHandler {
  /** 光标进了另一个小节（播放走到、拖动、点音符） */
  onBar?: (bar: MasterBarBounds) => void
  /** 当前小节的高亮换了位置；sameRow 为真时是同一行里挪过去，可以滑 */
  onBarMove?: (sameRow: boolean) => void

  private bar = -1
  private row = Number.NaN

  override placeBarCursor(...[cursor, bounds]: Parameters<TimeCursorHandler['placeBarCursor']>) {
    const bar = bounds.barBounds.masterBarBounds
    this.onBarMove?.(bar.visualBounds.y === this.row)
    this.row = bar.visualBounds.y
    super.placeBarCursor(cursor, bounds)
    if (bar.index !== this.bar) {
      this.bar = bar.index
      this.onBar?.(bar)
    }
  }
}

/**
 * 乐谱，alphaTab 画。来源是 analysis.json 的 alphatex：每个声部一轨（人声、贝斯、吉他、钢琴、其他），
 * 选哪些声部、用什么形式（五线 / 六线 / 简谱，可叠加）都在这里切换，不用重新编排。
 * 六线谱只有弦乐器轨有（人声也排了吉他指法）；没有调弦的轨只选了六线时退回五线。
 * 光标跟着引擎走：每一拍按 analysis.grid.beats 做同步点（谱里第 i 小节就是分析里的第 i 小节），
 * alphaTab 用外部媒体模式，只读时间、点音符时请引擎 seek，自己不出声。它的播放状态也跟着引擎：
 * 只有它认为在播放时才高亮当前音符、用过渡动画挪光标。
 * 滚动自己管：播放时把当前这一行滚到视口偏上的位置，暂停时只在光标跳到看不见的地方才滚；重新排版后原来看的那一行留在原处。
 */

const props = defineProps<{ id: string; analysis: Analysis; pins?: Record<string, number>; busy: boolean }>()
const emit = defineEmits<{ change: [patch: Partial<JobOptions>] }>()

function stored<T>(key: string, fallback: T[]): T[] {
  try {
    const v = JSON.parse(localStorage.getItem(key) ?? '')
    return Array.isArray(v) && v.length ? v : fallback
  } catch {
    return fallback
  }
}

/** 选过的声部 id（轨的短名，后端写的 vocals、bass…），跨歌记住；这首歌没有的也留着 */
const parts = ref<string[]>(stored('bapu.scoreTracks', ['vocals']))
const forms = ref<Form[]>(stored<Form>('bapu.scoreForms', DEFAULT_FORMS))

const surface = ref<HTMLDivElement>()
const fretboard = ref<InstanceType<typeof Fretboard>>()
const api_ = shallowRef<alphaTab.AlphaTabApi | null>(null)
const score = shallowRef<alphaTab.model.Score | null>(null)
const state = ref<'loading' | 'empty' | 'ready' | 'error'>('loading')
const message = ref('')
const rendering = ref(false)

const tracks = computed(() => score.value?.tracks ?? [])
/** 实际显示的轨：选中且这首歌有的；一个都对不上时显示第一轨 */
const shown = computed(() => {
  const hit = tracks.value.filter(t => parts.value.includes(t.shortName))
  return hit.length ? hit : tracks.value.slice(0, 1)
})
const stringed = computed(() => shown.value.filter(isStringed))
const anyStringed = computed(() => stringed.value.length > 0)

const shifts = useShifts(props.id, t => t.shortName)
/** 编辑指法时按后端排的原样显示，点的音才对得上 */
const shiftNow = (t: alphaTab.model.Track) => (editing.value ? UNSHIFTED : shifts.shiftOf(t))
/** 听着录音（分轨、原曲） */
const recorded = computed(() => engine.state.tracks.some(t => t.on && t.id !== 'click' && !isMidi(t.id)))

function shiftTracks(list: alphaTab.model.Track[]) {
  for (const t of list) if (isStringed(t)) shifts.apply(t, shiftNow(t))
}
/** 移了八度的声部，MIDI 跟着响谱上的音 */
function shiftSound(list: alphaTab.model.Track[]) {
  const map = new Map<string, PitchShift>()
  for (const t of list) {
    const { octave } = shiftNow(t)
    const range = octave ? rangeOfTrack(t) : null
    if (!range) continue
    const kept = shifts.resultOf(t)?.keptAt
    map.set(t.shortName, (pitch, at) => {
      const to = pitch + octave * 12
      const stays = at ? kept?.has(spotKey(at.bar, at.beat * 960)) : to < range[0] || to > range[1]
      return stays ? pitch : to
    })
  }
  engine.setShifts(map)
}
function changeShift(t: alphaTab.model.Track, shift: Shift) {
  const { octave } = shifts.shiftOf(t)
  shifts.set(t, shift)
  shiftTracks([t])
  if (octave !== shift.octave) shiftSound(tracks.value)
  requestRender()
}

const editing = ref(false)
const selectedNote = ref('')
const allOccurrences = ref(false)
const activeNote = computed(() => props.analysis.positions?.find(n => n.id === selectedNote.value))
const canEdit = computed(() => !!props.pins && !!props.analysis.solo_source && shown.value.some(t => t.shortName === 'solo'))
const pitchNames = ['C', 'C♯', 'D', 'E♭', 'E', 'F', 'F♯', 'G', 'A♭', 'A', 'B♭', 'B']

function toggleEditor() {
  editing.value = !editing.value
  selectedNote.value = ''
  allOccurrences.value = false
  if (!editing.value) return
  if (!forms.value.includes('tabs')) forms.value = [...forms.value, 'tabs']
  if (!props.analysis.positions) emit('change', {})
}

function pinString(string: number | null) {
  const active = activeNote.value
  if (!active || props.busy) return
  const pins = { ...props.pins }
  for (const note of props.analysis.positions ?? []) {
    if (note.id !== active.id && !(allOccurrences.value && note.pitch === active.pitch)) continue
    if (string === null) delete pins[note.id]
    else pins[note.id] = string
  }
  emit('change', { string_overrides: pins })
}

watch(editing, () => {
  if (!tracks.value.some(t => isShifted(shifts.shiftOf(t)))) return
  shiftTracks(tracks.value)
  shiftSound(tracks.value)
  requestRender()
})
watch(canEdit, enabled => {
  if (!enabled) editing.value = false
})

/** 只增减点到的那一轨，别的歌记住的选择不动；这首歌至少留一轨 */
function toggleTrack(id: string) {
  const ids = shown.value.map(t => t.shortName)
  if (ids.includes(id)) {
    if (ids.length > 1) parts.value = parts.value.filter(p => p !== id)
  } else {
    parts.value = [...new Set([...parts.value, ...ids, id])]
  }
}

const MIN_PAIR_SCALE = 0.78
const MIN_PAIR_MARGIN = 16

// Measure unwrapped notation once per arrangement. Lazy layout produces bounds
// without painting a second copy of the score or touching the playback cursor.
function measureTabPairs(settings: alphaTab.Settings, s: alphaTab.model.Score, tracks: alphaTab.model.Track[]) {
  const dense = new Set<number>()
  for (const track of tracks)
    for (const staff of track.staves)
      if (staff.showTablature)
        for (const bar of staff.bars)
          if (bar.voices.some(v => v.beats.length >= 12)) dense.add(bar.index)
  const widths = { single: dense.size ? 540 : 410, pair: 0 }
  if (dense.size < 2) return widths

  const probe = new alphaTab.Settings()
  Object.assign(probe.core, settings.core, { enableLazyLoading: true })
  Object.assign(probe.notation, settings.notation)
  Object.assign(probe.display, settings.display, {
    layoutMode: alphaTab.LayoutMode.Horizontal, scale: 1, padding: [0, 0],
  })
  const renderer = new alphaTab.rendering.ScoreRenderer(probe)
  try {
    renderer.width = A4_WIDTH
    renderer.renderScore(s, tracks.map(t => t.index))
    const bars = renderer.boundsLookup?.staffSystems[0]?.bars
    if (!bars || bars.length < 2) return widths
    const first = bars[0]
    const start = (bar: MasterBarBounds) => bar.bars[0]?.beats[0]?.onNotesX ?? bar.visualBounds.x
    // The first measure already includes the clef and time signature. Remove
    // the ordinary note inset when estimating the start of subsequent lines.
    const inset = start(bars[1]) - bars[1].visualBounds.x
    const header = Math.max(0, start(first) - inset)
    const pairs: number[] = []
    for (let i = 1; i < bars.length; i++) {
      const left = bars[i - 1]
      const right = bars[i]
      if (!dense.has(left.index) || !dense.has(right.index)) continue
      const prefix = i === 1 ? first.visualBounds.x : header
      pairs.push(prefix + left.visualBounds.w + right.visualBounds.w)
    }
    // An exceptionally wide passage in a long score can still wrap independently.
    if (!pairs.length) return widths
    pairs.sort((a, b) => a - b)
    widths.pair = Math.ceil(pairs[Math.floor(pairs.length * 0.9)]) + 2
    return widths
  } finally {
    renderer.destroy()
  }
}

let tabWidths = { single: 410, pair: 0 }

function fit(settings: alphaTab.Settings, width: number, measure = false): boolean {
  if (width <= 0) return false
  const display = settings.display
  const [zoom, padX, padY] = sizing(width)
  const sheet = score.value?.stylesheet
  const orientation = alphaTab.model.TrackNameOrientation
  const direction = width < 720 ? orientation.Vertical : orientation.Horizontal
  const rotate = sheet && sheet.firstSystemTrackNameOrientation !== direction
  if (rotate) {
    sheet.firstSystemTrackNameOrientation = direction
    sheet.otherSystemsTrackNameOrientation = direction
  }
  if ((measure || rotate) && score.value)
    tabWidths = measureTabPairs(settings, score.value, shown.value)

  // Spend margin space before shrinking the type. Below the legibility
  // threshold, leave wrapping entirely to the native page layout.
  const { single: minRoom, pair: pairWidth } = tabWidths
  let scale = Math.min(zoom, Math.max(0.5, (width - 2 * padX) / minRoom))
  let margin = padX
  if (pairWidth > 0 && width - 2 * padX < pairWidth * scale) {
    const candidate = Math.min(scale, (width - 2 * MIN_PAIR_MARGIN) / pairWidth)
    if (candidate >= MIN_PAIR_SCALE) {
      // Keep the zoom steps consistent with the rest of the page.
      scale = Math.max(MIN_PAIR_SCALE, Math.floor(candidate * 20) / 20)
      margin = Math.min(padX, Math.max(MIN_PAIR_MARGIN, Math.floor((width - pairWidth * scale) / 2)))
    }
  }
  scale *= noteSize.value / 100
  if (!rotate && display.scale === scale && display.padding[0] === margin && display.padding[1] === padY) return false
  display.scale = scale
  display.padding = [margin, padY]
  return true
}

/** alphaTex 的报错带行列号，其他只有消息 */
function describe(error: unknown): string {
  type Diag = { message: string; start?: { line: number; col: number } }
  const cause = (error as { cause?: Record<string, { items?: Diag[] } | undefined> }).cause
  const items = cause
    ? [cause.lexerDiagnostics, cause.parserDiagnostics, cause.semanticDiagnostics].flatMap(bag => bag?.items ?? [])
    : []
  if (items.length) return items.slice(0, 5).map(i => `${i.start ? `${i.start.line}:${i.start.col} ` : ''}${i.message}`).join('\n')
  return error instanceof Error ? error.message : String(error)
}

/** 每小节各拍的起点（秒），最后多一个小节的终点。录音里的拍子有快有慢，小节内也不能当匀速 */
const beatTimes = computed(() => {
  const { bars, grid, duration } = props.analysis
  return bars.map((bar, i) => {
    const end = Math.max(bar.time, bars[i + 1]?.time ?? duration)
    const inner = grid.beats.slice(bar.start_beat + 1, bar.start_beat + bar.beats)
    const times = [bar.time, ...inner, end]
    if (times.length === bar.beats + 1 && times.every((t, k) => !k || t >= times[k - 1])) return times
    return Array.from({ length: bar.beats + 1 }, (_, k) => bar.time + ((end - bar.time) * k) / bar.beats)
  })
})

function applySync(s: alphaTab.model.Score) {
  const points = beatTimes.value.slice(0, s.masterBars.length).flatMap((times, barIndex) =>
    times.slice(0, -1).map((t, k) => ({
      barIndex, barPosition: k / (times.length - 1), barOccurence: 0, millisecondOffset: Math.max(0, t * 1000),
    })))
  s.applyFlatSyncPoints(points)
}

/** 整份谱的版式，每份新谱设一次 */
function applyStylesheet(s: alphaTab.model.Score) {
  const m = alphaTab.model
  const sheet = s.stylesheet
  // Keep full labels on every system. Narrow pages rotate them in fit().
  sheet.singleTrackTrackNamePolicy = m.TrackNamePolicy.Hidden
  sheet.multiTrackTrackNamePolicy = m.TrackNamePolicy.AllSystems
  sheet.firstSystemTrackNameMode = m.TrackNameMode.FullName
  sheet.otherSystemsTrackNameMode = m.TrackNameMode.FullName
  sheet.firstSystemTrackNameOrientation = m.TrackNameOrientation.Horizontal
  sheet.otherSystemsTrackNameOrientation = m.TrackNameOrientation.Horizontal
  // 小节线贯穿一行里的所有谱表：哪几条谱表是同一行一眼能看出来
  sheet.extendBarLines = true
}

/** 被摘掉的和弦名，留着放回去 */
const hiddenChords = new WeakMap<alphaTab.model.Beat, string>()

/** 每一轨都带着同一套和弦名。几个声部一起看时只留最上面那一轨的，其余的摘掉，不然每条谱表上面都重复一遍 */
function showChords(track: alphaTab.model.Track, on: boolean) {
  for (const staff of track.staves)
    for (const bar of staff.bars)
      for (const voice of bar.voices)
        for (const beat of voice.beats) {
          if (!on && beat.chordId) {
            hiddenChords.set(beat, beat.chordId)
            beat.chordId = null
          } else if (on && hiddenChords.has(beat)) {
            beat.chordId = hiddenChords.get(beat)!
            hiddenChords.delete(beat)
          }
        }
}

function applyLayout(s: alphaTab.model.Score) {
  s.stylesheet.tabConfig.rests = { isVisible: !rhythmElsewhere(forms.value), staffPlacement: 1 }
  const top = shown.value[0]
  // 声部名默认跟小节线一个颜色
  const label = alphaTab.model.Color.fromJson(INK[paper()].label)
  for (const track of s.tracks) {
    track.style ??= new alphaTab.model.TrackStyle()
    track.style.colors.set(alphaTab.model.TrackSubElement.TrackName, label)
    showChords(track, track === top || !shown.value.includes(track))
    for (const staff of track.staves) showForms(staff, forms.value)
  }
}

function render() {
  const a = api_.value
  const s = score.value
  if (!a || !s || !surface.value) return
  applyLayout(s)
  const display = a.settings.display
  // 一行里不止一条谱表时，行和行之间多空一些，和行内谱表的间距拉开
  const stacked = shown.value.length > 1 || shown.value.some(t => t.staves.some(st => +st.showStandardNotation + +st.showTablature + +st.showNumbered > 1))
  const gap = stacked ? 30 : 10
  const rhythm = rhythmMode(forms.value)
  const notation = a.settings.notation
  const rhythmChanged = notation.rhythmMode !== rhythm
  notation.rhythmMode = rhythm
  const changed = fit(a.settings, surface.value.clientWidth, true) || display.systemPaddingBottom !== gap || rhythmChanged
  display.systemPaddingBottom = gap
  if (changed) a.updateSettings()
  saveAnchor()
  a.renderScore(s, shown.value.map(t => t.index))
}

let renderQueued = false
/** 排版是同步的大块活：一帧里不管要求几次（连点几个声部、形式，新谱和配色一起变）只排一次，并且排在这一帧画完之后 */
async function requestRender() {
  if (!score.value) return
  rendering.value = true
  if (renderQueued) return
  renderQueued = true
  await afterPaint()
  renderQueued = false
  render()
}

function output(): alphaTab.synth.IExternalMediaSynthOutput | null {
  const o = api_.value?.player?.output as alphaTab.synth.IExternalMediaSynthOutput | undefined
  return o && 'updatePosition' in o ? o : null
}

const cursor = new BarCursorHandler()

function push() {
  // 停在第一小节之前（曲首的空白）时按第一小节算：那里没有拍子，alphaTab 重新排版后不会更新小节高亮
  const t = engine.state.playing ? engine.heard() : Math.max(engine.time(), props.analysis.bars[0]?.time ?? 0)
  output()?.updatePosition(t * 1000)
  moveCursor()
}

/** 小节 mb 里光标经过的点，位置是小节内的比例。各声部、各谱表的拍合在一起 */
const cursorPaths = new WeakMap<alphaTab.rendering.BoundsLookup, Map<number, Path>>()
function pathOf(lookup: alphaTab.rendering.BoundsLookup, mb: MasterBarBounds): Path {
  let byBar = cursorPaths.get(lookup)
  if (!byBar) cursorPaths.set(lookup, (byBar = new Map()))
  let path = byBar.get(mb.index)
  if (!path) {
    const ticks = api_.value?.score?.masterBars[mb.index]?.calculateDuration() || 1
    const starts = mb.bars.flatMap(bar => bar.beats.map((b): [number, number] => [b.beat.playbackStart / ticks, b.onNotesX]))
    byBar.set(mb.index, (path = cursorPath(lookup, mb, starts, 1)))
  }
  return path
}

/** 第 t 秒在谱上的位置：第几小节，和在小节里走了几成（按每一拍的时间，也就是 alphaTab 的同步点） */
function locate(t: number): [bar: number, part: number] {
  const bars = props.analysis.bars
  const i = Math.max(0, barAt(bars, t))
  const times = beatTimes.value[i]
  const beats = times.length - 1
  let k = 0
  while (k < beats - 1 && times[k + 1] <= t) k++
  const part = Math.min(1, Math.max(0, (t - times[k]) / (times[k + 1] - times[k] || 1)))
  return [i, (k + part) / beats]
}

/** 指板图用的位置 */
function position(): Position | null {
  if (!props.analysis.bars.length) return null
  const [bar, part] = locate(now.value)
  return { bar, tick: part * (score.value?.masterBars[bar]?.calculateDuration() ?? 0), ahead: [0, 1, 2, 3, 4].map(i => bar + i) }
}

/** 按引擎时间摆光标 */
function moveCursor() {
  const c = cursor.beatCursor
  const lookup = api_.value?.boundsLookup
  if (!c || !lookup || !props.analysis.bars.length) return
  const [i, pos] = locate(engine.heard())
  const mb = lookup.findMasterBarByIndex(i)
  if (!mb) return
  moveTo(c, mb, along(pathOf(lookup, mb), pos))
}

/**
 * alphaTab 的播放状态跟着引擎。它不出声也不计时（时间是 push 给的），但只有它认为在播放时
 * 才高亮当前音符、用过渡动画把光标挪到下一拍；一直停在暂停状态的话光标是每帧摆一次，也没有高亮。
 */
function syncPlayer() {
  const a = api_.value
  if (!a) return
  const playing = a.playerState === alphaTab.synth.PlayerState.Playing
  if (engine.state.playing && !playing) {
    if (a.isReadyForPlayback) a.play()
  } else if (!engine.state.playing && playing) {
    a.pause()
  }
}

/** 当前行和视口边缘至少留这么多 */
const EDGE = 12
/** 播放中用户自己滚过之后，这么久之内不把谱面拉回当前行 */
const HOLD_MS = 3000

let scroller: HTMLElement | null = null
let holdUntil = 0
/** 正在重新排版：这期间光标换小节不跟，排完由 restoreAnchor 定位置 */
let relayout = false
/** 眼前看的位置：视口顶上那一行的第一个小节（谱面开头还露着时是 -1，指谱面顶），和它离视口上沿的距离。重新排版后把它放回原处 */
let anchor: { bar: number; offset: number } | null = null
/** 上一次排完版时谱面的宽度 */
let laidOut = 0
/** restoreAnchor 把滚动位置放在了哪里：还停在这儿就说明 anchor 没过时 */
let restoredTop = Number.NaN
let anchorTimer = 0
/** 光标所在的小节 */
let cursorBar = -1

/** 谱面露在外面的那一段：上沿在谱面里的 y，和高度。粘在面板顶上的页头、底下的指板图盖住的部分不算 */
function viewport() {
  if (!scroller || !surface.value) return null
  const box = scroller.getBoundingClientRect()
  const head = scroller.querySelector('.page-top')
  const sticky = head && getComputedStyle(head).position === 'sticky' ? head.getBoundingClientRect().bottom : box.top
  const top = Math.max(box.top, sticky)
  const neck = fretboard.value?.$el.offsetHeight ?? 0 // 没有弦乐器轨时它是空的
  return { top: top - surface.value.getBoundingClientRect().top, height: box.top + scroller.clientHeight - neck - top }
}

/** 小节所在的那一行（几个声部、几种形式叠在一起算一行） */
const rowOf = (bar: MasterBarBounds) => (bar.staffSystemBounds ?? bar).visualBounds

function inView(bar: MasterBarBounds, v = viewport()): boolean {
  if (!v) return true
  const row = rowOf(bar)
  return row.y >= v.top && row.y + row.h <= v.top + v.height
}

/** 把小节所在的一行滚到视口偏上的位置，下面多露几行接下来的；整行比视口还高就顶着上沿 */
function reveal(bar: MasterBarBounds, v = viewport()) {
  if (!v || !scroller) return
  const row = rowOf(bar)
  const room = v.height - row.h
  const offset = room > EDGE * 2 ? Math.max(EDGE, room * 0.38) : EDGE
  glide(scroller, scroller.scrollTop + row.y - v.top - offset)
}

/** 小节那一行不在视口里才滚过去 */
function revealIfHidden(bar: MasterBarBounds) {
  const v = viewport()
  if (v && !inView(bar, v)) reveal(bar, v)
}

/** 光标进了另一个小节。播放时跟着走；暂停时（拖进度、跳小节）只有它跑到看不见的地方才滚 */
function follow(bar: MasterBarBounds) {
  cursorBar = bar.index
  if (relayout) return
  if (engine.state.playing) {
    if (performance.now() >= holdUntil) reveal(bar)
  } else {
    revealIfHidden(bar)
  }
}

function saveAnchor() {
  const v = viewport()
  const lookup = api_.value?.boundsLookup
  // 窗口宽度变了、alphaTab 还没重排的这一段，页面已经按新宽度折过行，行的位置还是旧的，对不上：留着之前记的
  if (!v || !lookup || surface.value?.clientWidth !== laidOut) return
  // 谱面开头还露着：留住谱面顶的位置（窄屏上页头、工具栏的行数会跟着宽度变，把它挤走）
  if (v.top <= 0) return void (anchor = { bar: -1, offset: -v.top })
  // 光标那一行露着就让它留在原处，否则拿视口顶上那一行当参照
  const at = lookup.findMasterBarByIndex(cursorBar)
  const bar = at && inView(at, v) ? at : lookup.staffSystems.find(r => r.visualBounds.y + r.visualBounds.h > v.top)?.bars[0]
  if (bar) anchor = { bar: bar.index, offset: rowOf(bar).y - v.top }
}

/** 滚动之后隔一小会儿记一次位置。重排后放回原处的那一下不算，不然来回拖窗口宽度，参照的小节会一行一行往前漂 */
function trackAnchor() {
  if (anchorTimer) return
  anchorTimer = window.setTimeout(() => {
    anchorTimer = 0
    if (scroller?.scrollTop !== restoredTop) saveAnchor()
  }, 100)
}

/** 换形式、换声部、改窗口宽度都会让每一行的位置变掉，滚动位置不动的话眼前就换成了别的小节 */
function restoreAnchor() {
  const v = viewport()
  if (!v || !anchor || !scroller) return
  const bar = api_.value?.boundsLookup?.findMasterBarByIndex(anchor.bar)
  if (anchor.bar >= 0 && !bar) return
  stopGlide(scroller)
  scroller.scrollTop += (bar ? rowOf(bar).y : 0) - v.top - anchor.offset
  restoredTop = scroller.scrollTop
}

/** 用户自己在滚：停下正在进行的滚动，播放中的跟随也先让一让 */
function onUserScroll(e: Event) {
  // 按在滚动条上才算；点谱面、点按钮不算
  if (e.type === 'pointerdown' && e.target !== scroller) return
  if (scroller) stopGlide(scroller)
  holdUntil = performance.now() + HOLD_MS
}

let seekingFromClick = false

/** 等到下一次绘制之后；标签页在后台时 rAF 不触发，最多等 100ms */
function afterPaint(): Promise<void> {
  return new Promise(resolve => {
    const done = () => setTimeout(resolve, 0)
    requestAnimationFrame(done)
    setTimeout(resolve, 100)
  })
}

function notationElements() {
  const E = alphaTab.NotationElement
  return new Map([
    // 力度是 alphaTab 自己补的默认值，分析里没有；调弦永远是标准调弦
    [E.EffectDynamics, false],
    [E.GuitarTuning, false],
  ])
}

/** 建 alphaTab 实例，整个组件只建一次；之后换谱走 load()，换配色改设置 */
function mount() {
  if (!surface.value) return
  const a = new alphaTab.AlphaTabApi(surface.value, {
    core: {
      useWorkers: false,
      enableLazyLoading: true,
      smuflFontSources: new Map([[alphaTab.FontFileFormat.Woff2, bravuraUrl]]),
    },
    display: {
      // Let alphaTab wrap measured bars before it compresses individual glyphs.
      layoutMode: alphaTab.LayoutMode.Page,
      spacingRatio: 2,
      // At a 2:1 spacing ratio the default force makes even empty measures fill a line.
      stretchForce: 0.2,
      staffPaddingLeft: 0,
      resources: { ...colors(paper()), ...fonts() },
    },
    notation: { elements: notationElements() },
    player: {
      enablePlayer: true,
      playerMode: alphaTab.PlayerMode.EnabledExternalMedia,
      enableCursor: true,
      enableAnimatedBeatCursor: true,
      enableUserInteraction: true,
      enableSeekToClick: false,
      // 引擎不支持只播一段：拖出来的选区没有用，还会让 alphaTab 在选区末尾自己停下
      enablePlaybackRangeSelection: false,
      // 滚动自己管，见 follow()
      scrollMode: alphaTab.ScrollMode.Off,
    },
  } as never)
  cursor.onBar = follow
  cursor.onBeatCursor = moveCursor
  // class 归 Vue 管，这里用属性
  cursor.onBarMove = sameRow => surface.value?.toggleAttribute('data-sliding', sameRow)
  a.customCursorHandler = cursor
  api_.value = a

  // 窗口宽度变了，alphaTab 自己会重排；先按新宽度定缩放和留白。
  // 它接下来做的是只挪小节的快速重排，留白用的还是上次完整排版时算好的，所以档位变了要先完整排一遍
  a.resize.on(e => {
    if (!fit(a.settings, e.newWidth)) return
    a.updateSettings()
    // Repaint with the updated page margins.
    if (a.score) requestRender()
  })
  a.renderStarted.on(() => {
    relayout = true
  })
  a.renderFinished.on(() => {
    rendering.value = false
    push()
  })
  a.postRenderFinished.on(() => {
    laidOut = surface.value?.clientWidth ?? 0
    restoreAnchor()
    if (!anchor) saveAnchor()
    relayout = false
  })
  a.error.on(e => {
    relayout = false
    state.value = 'error'
    message.value = e.message
  })
  a.playerReady.on(() => {
    const o = output()
    if (!o) return
    // 播放由引擎管：alphaTab 换谱时会停下并回到开头，这些不能传到引擎；只有点音符时才 seek
    o.handler = {
      get backingTrackDuration() {
        return engine.state.duration * 1000
      },
      playbackRate: 1,
      masterVolume: 0,
      seekTo: (ms: number) => {
        if (seekingFromClick) engine.seek(ms / 1000)
      },
      play: () => {},
      pause: () => {},
    }
    // 这个事件是在 alphaTab 装载 MIDI 的半路上发的，等它装完再同步播放状态
    queueMicrotask(() => {
      syncPlayer()
      push()
    })
  })
  a.beatMouseDown.on(beat => {
    if (editing.value) {
      const bar = beat.voice.bar
      if (bar.staff.track.shortName !== 'solo' || props.busy) return
      const measure = props.analysis.bars[bar.index]
      if (!measure) return
      const fraction = beat.playbackStart / bar.masterBar.calculateDuration()
      const tick = Math.round((measure.start_beat + fraction * measure.beats) * props.analysis.ticks_per_beat)
      selectedNote.value = props.analysis.positions?.find(n => n.tick <= tick && tick < n.end)?.id ?? ''
      return
    }
    seekingFromClick = true
    try {
      a.tickPosition = beat.absolutePlaybackStart
    } finally {
      seekingFromClick = false
    }
  })

  load()
}

let loadSeq = 0
/** 把 analysis.alphatex 解析成谱换上去。实例留着不重建：重新编排后只是换一份谱 */
async function load() {
  const a = api_.value
  if (!a) return
  const seq = ++loadSeq
  if (score.value) rendering.value = true
  // 解析 alphaTex 是同步的大块活：先让这一帧（视图选择器的高亮、排版中的提示）画出来再做
  await afterPaint()
  if (api_.value !== a || seq !== loadSeq) return
  try {
    const tex = props.analysis.alphatex
    if (!tex) {
      score.value = null
      rendering.value = false
      state.value = 'empty'
      return
    }
    const s = alphaTab.importer.ScoreLoader.loadAlphaTex(tex, a.settings)
    applySync(s)
    applyStylesheet(s)
    shiftTracks(s.tracks)
    shiftSound(s.tracks)
    if (!editing.value && props.analysis.solo_source && s.tracks.some(t => t.shortName === 'solo')) {
      parts.value = ['solo']
      forms.value = ['tabs', 'numbered']
    }
    score.value = s
    state.value = 'ready'
    // 容器在 ready 之前是隐藏的，等它显示出来再排版（alphaTab 按容器宽度分行）
    await nextTick()
    requestRender()
  } catch (e) {
    rendering.value = false
    state.value = 'error'
    message.value = describe(e)
  }
}

function downloadGp() {
  const s = score.value
  if (!s) return
  // 导出的文件里每一轨都带和弦名，不管现在屏幕上摘掉了哪些
  for (const track of s.tracks) showChords(track, true)
  saveGp(s, api_.value?.settings, props.analysis.title)
  applyLayout(s)
}

watch(
  () => engine.state.playing,
  playing => {
    syncPlayer()
    if (!playing) return push()
    // 开始播放：之前滚到别处看的话，回到光标那一行
    holdUntil = 0
    const bar = api_.value?.boundsLookup?.findMasterBarByIndex(cursorBar)
    if (bar) revealIfHidden(bar)
  },
)
// 播放时每帧（clock 的 now 每帧更新）把引擎的时间告诉 alphaTab；暂停时位置变了（拖动、点小节）也推一次
watch(now, push)

watch(parts, p => {
  localStorage.setItem('bapu.scoreTracks', JSON.stringify(p))
  requestRender()
})
watch(forms, f => {
  localStorage.setItem('bapu.scoreForms', JSON.stringify(f))
  requestRender()
})
watch(noteSize, requestRender)
// 夜间模式换纸：把新颜色写进设置重画，实例和谱都不动
watch(scheme, () => {
  const a = api_.value
  if (!a) return
  recolor(a.settings)
  a.updateSettings()
  requestRender()
})
watch(() => props.analysis, (a, old) => {
  if (a.alphatex !== old?.alphatex) return void load()
  // 谱没变、小节时间变了，只更新同步点
  if (score.value) {
    applySync(score.value)
    api_.value?.updateSyncPoints()
    push()
  }
})

const SCROLL_INPUTS = ['wheel', 'touchmove', 'pointerdown'] as const

onMounted(() => {
  if (surface.value) scroller = scrollParent(surface.value)
  for (const type of SCROLL_INPUTS) scroller?.addEventListener(type, onUserScroll, { passive: true })
  scroller?.addEventListener('scroll', trackAnchor, { passive: true })
  mount()
})
onBeforeUnmount(() => {
  if (scroller) stopGlide(scroller)
  for (const type of SCROLL_INPUTS) scroller?.removeEventListener(type, onUserScroll)
  scroller?.removeEventListener('scroll', trackAnchor)
  clearTimeout(anchorTimer)
  // 别的视图画的是没移的音，声音也换回去
  engine.setShifts(new Map())
  api_.value?.destroy()
})
</script>

<template>
  <div class="score score-paper-host" :data-paper="paperWidth">
    <!-- 声部、形式放在页面顶上视图切换的那一排（App 的 #view-tools），跟着页头粘在顶上 -->
    <Teleport v-if="state === 'ready'" to="#view-tools" defer>
    <div class="score__tools">
      <div class="score__group" role="group" aria-label="声部">
        <button
          v-for="t in tracks"
          :key="t.index"
          type="button"
          class="chip"
          :aria-pressed="shown.includes(t)"
          @click="toggleTrack(t.shortName)"
        >
          {{ t.name }}
        </button>
      </div>
      <span class="score__sep" aria-hidden="true" />
      <div class="score__group" role="group" aria-label="形式">
        <button
          v-for="f in FORMS"
          :key="f.value"
          type="button"
          class="chip"
          :aria-pressed="forms.includes(f.value)"
          :disabled="f.value === 'tabs' && !anyStringed"
          @click="forms = toggle(forms, f.value)"
        >
          {{ f.label }}
        </button>
      </div>
      <button type="button" class="chip" :aria-pressed="fretboardOn && anyStringed" :disabled="!anyStringed" @click="fretboardOn = !fretboardOn">指板</button>
      <ShiftMenu :tracks="stringed" :shifts="shifts" :recorded="recorded" :disabled="editing" @change="changeShift" />
      <LayoutMenu :host="surface?.parentElement" />
      <button v-if="canEdit" type="button" class="chip" :aria-pressed="editing" :disabled="busy" @click="toggleEditor">
        {{ editing ? '完成指法' : '编辑指法' }}
      </button>
      <span v-if="rendering" class="spinner text-text-3" role="status" aria-label="排版中" />
      <RButton class="ml-auto" size="sm" variant="ghost" icon="i-jannchie-download" label="下载 Guitar Pro 文件" @click="downloadGp">.gp</RButton>
      <div v-if="editing" class="score__positions" role="group" aria-label="选择吉他弦品">
        <template v-if="activeNote">
          <strong>{{ pitchNames[activeNote.pitch % 12] }}{{ Math.floor(activeNote.pitch / 12) - 1 }}</strong>
          <button v-for="(fret, string) in activeNote.choices" :key="string" class="chip" type="button"
            :disabled="busy" :aria-pressed="activeNote.fixed && activeNote.string === Number(string)"
            @click="pinString(Number(string))">{{ string }} 弦 {{ fret }} 品</button>
          <button type="button" class="chip" :aria-pressed="!activeNote.fixed" :disabled="busy" @click="pinString(null)">
            自动{{ activeNote.fixed ? '' : ` · ${activeNote.string} 弦 ${activeNote.fret} 品` }}
          </button>
          <label><input v-model="allOccurrences" type="checkbox" :disabled="busy" /> 同步整轨同音高</label>
        </template>
        <span v-else>{{ busy ? '正在编排…' : '点选主音吉他谱上的音符，再选择弦和品。选择后自动保存。' }}</span>
      </div>
    </div>
    </Teleport>

    <div v-if="state === 'empty'" class="empty-state">
      <span class="empty-icon"><span class="i-jannchie-file-music" aria-hidden="true" /></span>
      <p class="empty-title">这首还没有乐谱，重新编排一次就有了</p>
    </div>
    <div v-else-if="state === 'error'" class="empty-state">
      <span class="empty-icon empty-icon--danger"><span class="i-jannchie-alert-triangle" aria-hidden="true" /></span>
      <p class="empty-title">乐谱读不出来</p>
      <pre class="empty-text score__err">{{ message }}</pre>
    </div>
    <div v-else-if="state === 'loading'" class="empty-state">
      <span class="spinner text-text-3" role="status" aria-label="载入中" />
    </div>

    <div ref="surface" class="score__surface score-paper" :class="{ 'is-hidden': state !== 'ready' }" />
    <Fretboard ref="fretboard" v-if="state === 'ready' && fretboardOn" :tracks="shown" :position="position" :playing="engine.state.playing" :version="shifts.version.value" />
  </div>
</template>

<style scoped>
.score__positions {
  flex-basis: 100%;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.5rem;
  font-size: 0.8125rem;
}

.score__tools {
  display: flex;
  flex: 1;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  min-width: 0;
}

.score__group {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem;
}

.score__sep {
  width: 1px;
  height: 1rem;
  background: var(--line);
}

.score__surface.is-hidden {
  display: none;
}

.score__err {
  max-width: 36rem;
  font-family: var(--font-mono);
  font-size: 0.75rem;
  white-space: pre-wrap;
  text-align: left;
}

/* 同一行里换小节，高亮滑过去；换行、重新排版时直接到位（ForwardCursorHandler.onBarMove） */
.score__surface[data-sliding] :deep(.at-cursor-bar) {
  transition: transform var(--duration-base) var(--ease);
}

/* 正在响的音符。播放中才有（syncPlayer） */
.score :deep(.at-highlight *) {
  fill: var(--now);
  stroke: var(--now);
}

@media (prefers-reduced-motion: reduce) {
  .score__surface[data-sliding] :deep(.at-cursor-bar) {
    transition: none;
  }
}
</style>
