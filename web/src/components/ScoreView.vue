<script setup lang="ts">
import * as alphaTab from '@coderline/alphatab'
import bravuraUrl from '@coderline/alphatab/font/Bravura.woff2?url'
import { scheme } from 'harl-ui/scheme'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import type { Analysis } from '../api'
import { now } from '../clock'
import { engine } from '../engine'
import { glide, scrollParent, stopGlide } from '../scroll'

type Handler = alphaTab.ToNextBeatAnimatingCursorHandler
type BeatBounds = alphaTab.rendering.BeatBounds
type MasterBarBounds = alphaTab.rendering.MasterBarBounds

/**
 * alphaTab 默认的光标动画：下一拍换行时，光标动到这一拍 realBounds 的右端。
 * 简谱里行尾是休止（0）时这个右端在起点左边，光标会往回滑。这里改成不往回走：动到小节末尾。
 *
 * 播放中 alphaTab 每拍调一次 transitionBeatCursor（CSS 过渡挪到下一拍）；暂停时每次位置变化调 placeBeatCursor，
 * 位置是它在这一拍里按同一个右端插值出来的，所以两条路都要改。
 */
class ForwardCursorHandler extends alphaTab.ToNextBeatAnimatingCursorHandler {
  /** 光标进了另一个小节（播放走到、拖动、点音符） */
  onBar?: (bar: MasterBarBounds) => void
  /** 当前小节的高亮换了位置；sameRow 为真时是同一行里挪过去，可以滑 */
  onBarMove?: (sameRow: boolean) => void
  /** 位置不连续（拖进度、跳小节）之后置真：下一次过渡先把光标摆到位，不从旧位置滑过去 */
  snap = false

  private bar = -1
  private row = Number.NaN
  /** 每摆一次、每开始一次过渡加一：排在下一帧的过渡发现后面又有新的，就作废 */
  private seq = 0

  /** 行尾那一拍里被 alphaTab 往回插值的位置，换成朝小节末尾走 */
  private forward(bounds: BeatBounds, x: number): number {
    const from = bounds.onNotesX
    const back = bounds.realBounds.x + bounds.realBounds.w
    if (x >= from || back >= from) return x
    const bar = bounds.barBounds.masterBarBounds.visualBounds
    return from + (bar.x + bar.w - from) * Math.min(1, (from - x) / (from - back))
  }

  override placeBarCursor(...[cursor, bounds]: Parameters<Handler['placeBarCursor']>) {
    const bar = bounds.barBounds.masterBarBounds
    this.onBarMove?.(bar.visualBounds.y === this.row)
    this.row = bar.visualBounds.y
    super.placeBarCursor(cursor, bounds)
    if (bar.index !== this.bar) {
      this.bar = bar.index
      this.onBar?.(bar)
    }
  }

  override placeBeatCursor(...[cursor, bounds, startX]: Parameters<Handler['placeBeatCursor']>) {
    this.seq++
    this.snap = false
    super.placeBeatCursor(cursor, bounds, this.forward(bounds, startX))
  }

  override transitionBeatCursor(...[cursor, bounds, startX, nextX, duration, mode]: Parameters<Handler['transitionBeatCursor']>) {
    startX = this.forward(bounds, startX)
    if (nextX < startX) {
      const bar = bounds.barBounds.masterBarBounds.visualBounds
      nextX = Math.max(startX, bar.x + bar.w)
    }
    if (!this.snap) {
      this.seq++
      return super.transitionBeatCursor(cursor, bounds, startX, nextX, duration, mode)
    }
    // 先摆到位，下一帧再开始过渡：同一帧里摆了又挪，浏览器只看到最后的位置，还是会从旧位置滑过来
    this.placeBeatCursor(cursor, bounds, startX)
    const seq = this.seq
    requestAnimationFrame(() => {
      if (seq === this.seq) super.transitionBeatCursor(cursor, bounds, startX, nextX, duration, mode)
    })
  }
}

/**
 * 乐谱，alphaTab 画。来源是 analysis.json 的 alphatex：每个声部一轨（人声、贝斯、吉他、钢琴、其他），
 * 选哪些声部、用什么形式（五线 / 六线 / 简谱，可叠加）都在这里切换，不用重新编排。
 * 六线谱只有弦乐器轨有（人声也排了吉他指法）；没有调弦的轨只选了六线时退回五线。
 * 光标跟着引擎走：每个小节的起点按 analysis.bars[i].time 做同步点（谱里第 i 小节就是分析里的第 i 小节），
 * alphaTab 用外部媒体模式，只读时间、点音符时请引擎 seek，自己不出声。它的播放状态也跟着引擎：
 * 只有它认为在播放时才高亮当前音符、用过渡动画挪光标。
 * 滚动自己管：播放时把当前这一行滚到视口偏上的位置，暂停时只在光标跳到看不见的地方才滚；重新排版后原来看的那一行留在原处。
 */

const props = defineProps<{ analysis: Analysis }>()

alphaTab.Logger.logLevel = alphaTab.LogLevel.None

type Form = 'score' | 'tabs' | 'numbered'
const FORMS: { value: Form; label: string }[] = [
  { value: 'score', label: '五线' },
  { value: 'tabs', label: '六线' },
  { value: 'numbered', label: '简谱' },
]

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
const forms = ref<Form[]>(stored<Form>('bapu.scoreForms', ['numbered']))

const surface = ref<HTMLDivElement>()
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
const anyStringed = computed(() => shown.value.some(t => t.staves[0]?.isStringed))

/** 多选切换，至少留一个 */
function toggle<T>(list: T[], v: T): T[] {
  if (!list.includes(v)) return [...list, v]
  return list.length > 1 ? list.filter(x => x !== v) : list
}

/** 只增减点到的那一轨，别的歌记住的选择不动；这首歌至少留一轨 */
function toggleTrack(id: string) {
  const ids = shown.value.map(t => t.shortName)
  if (ids.includes(id)) {
    if (ids.length > 1) parts.value = parts.value.filter(p => p !== id)
  } else {
    parts.value = [...new Set([...parts.value, ...ids, id])]
  }
}

function token(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}

/** 谱面的颜色，跟着配色的 token 走 */
function colors() {
  const ink = token('--text')
  const faint = token('--text-3')
  const line = token('--line-3')
  return {
    staffLineColor: line,
    barSeparatorColor: line,
    barNumberColor: faint,
    mainGlyphColor: ink,
    secondaryGlyphColor: faint,
    scoreInfoColor: ink,
  }
}

/**
 * 谱面上的字用界面的正文字体。alphaTab 默认和弦名、声部名是 12px 斜体 Georgia（中文声部名落到衬线回退字体上），
 * 数字是 Arial；和弦名是扒谱最常看的东西，加粗放大一号。
 */
function fonts() {
  const sans = token('--font-sans')
  const E = alphaTab.NotationElement
  return {
    elementFonts: new Map([
      [E.EffectChordNames, `bold 13px ${sans}`],
      [E.TrackNames, `13px ${sans}`],
      [E.BarNumber, `11px ${sans}`],
    ]),
    numberedNotationFont: `16px ${sans}`,
    tablatureFont: `13px ${sans}`,
  }
}

/** 缩放和四周留白跟着谱面宽度走：窄屏上默认的 35px 留白和 0.95 的缩放一行只放得下一个小节 */
function fit(display: alphaTab.DisplaySettings, width: number): boolean {
  const [scale, padX, padY] = width < 520 ? [0.8, 10, 8] : width < 820 ? [0.88, 16, 10] : [0.95, 20, 12]
  if (display.scale === scale && display.padding[0] === padX) return false
  display.scale = scale
  display.padding = [padX, padY]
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

function applySync(s: alphaTab.model.Score) {
  const bars = props.analysis.bars
  const n = Math.min(s.masterBars.length, bars.length)
  const points = []
  for (let i = 0; i < n; i++)
    points.push({ barIndex: i, barPosition: 0, barOccurence: 0, millisecondOffset: Math.max(0, bars[i].time * 1000) })
  s.applyFlatSyncPoints(points)
}

/** 整份谱的版式，每份新谱设一次 */
function applyStylesheet(s: alphaTab.model.Score) {
  const m = alphaTab.model
  const sheet = s.stylesheet
  // 单声部不标名字，上面的按钮已经说了是哪一轨；多声部每一行都标，中文全名横着写（默认是竖排的英文短名，只标第一行）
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
  const f = new Set(forms.value)
  const top = shown.value[0]
  // 声部名默认跟小节线一个颜色，当字看太淡
  const label = alphaTab.model.Color.fromJson(token('--text-2'))
  for (const track of s.tracks) {
    track.style ??= new alphaTab.model.TrackStyle()
    track.style.colors.set(alphaTab.model.TrackSubElement.TrackName, label)
    showChords(track, track === top || !shown.value.includes(track))
    for (const staff of track.staves) {
      staff.showTablature = staff.isStringed && f.has('tabs')
      staff.showNumbered = f.has('numbered')
      staff.showStandardNotation = f.has('score') || (!staff.showTablature && !staff.showNumbered)
      staff.showSlash = false
    }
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
  const changed = fit(display, surface.value.clientWidth) || display.systemPaddingBottom !== gap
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

const cursor = new ForwardCursorHandler()

let pushed = Number.NaN
function push() {
  const t = engine.time()
  // 位置不连续（拖进度、跳小节）：光标直接到新位置，不从旧位置滑过去
  if (Math.abs(t - pushed) > 0.25) cursor.snap = true
  pushed = t
  output()?.updatePosition(t * 1000)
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

/** 谱面露在外面的那一段：上沿在谱面里的 y，和高度。粘在面板顶上的页头盖住的部分不算 */
function viewport() {
  if (!scroller || !surface.value) return null
  const box = scroller.getBoundingClientRect()
  const head = scroller.querySelector('.page-top')
  const sticky = head && getComputedStyle(head).position === 'sticky' ? head.getBoundingClientRect().bottom : box.top
  const top = Math.max(box.top, sticky)
  return { top: top - surface.value.getBoundingClientRect().top, height: box.top + scroller.clientHeight - top }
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

/** 建 alphaTab 实例，整个组件只建一次；之后换谱走 load()，换配色改设置 */
function mount() {
  if (!surface.value) return
  const E = alphaTab.NotationElement
  const a = new alphaTab.AlphaTabApi(surface.value, {
    core: {
      useWorkers: false,
      enableLazyLoading: true,
      smuflFontSources: new Map([[alphaTab.FontFileFormat.Woff2, bravuraUrl]]),
    },
    display: {
      layoutMode: alphaTab.LayoutMode.Page,
      scale: 0.95,
      padding: [20, 12],
      resources: { ...colors(), ...fonts() },
    },
    notation: {
      elements: new Map([
        [E.ScoreTitle, false],
        // 速度在页头写着；力度是 alphaTab 自己补的默认值，分析里没有；调弦永远是标准调弦
        [E.EffectTempo, false],
        [E.EffectDynamics, false],
        [E.GuitarTuning, false],
      ]),
    },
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
  // class 归 Vue 管，这里用属性
  cursor.onBarMove = sameRow => surface.value?.toggleAttribute('data-sliding', sameRow)
  a.customCursorHandler = cursor
  api_.value = a

  // 窗口宽度变了，alphaTab 自己会重排；先按新宽度定缩放和留白。
  // 它接下来做的是只挪小节的快速重排，留白用的还是上次完整排版时算好的，所以档位变了要先完整排一遍
  a.resize.on(e => {
    if (!fit(a.settings.display, e.newWidth)) return
    a.updateSettings()
    if (a.score) a.render()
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
  const bytes = new alphaTab.exporter.Gp7Exporter().export(s, api_.value?.settings)
  applyLayout(s)
  const url = URL.createObjectURL(new Blob([bytes as BlobPart], { type: 'application/octet-stream' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `${props.analysis.title}.gp`
  link.click()
  URL.revokeObjectURL(url)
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
watch(() => props.analysis, (a, old) => {
  if (a.alphatex !== old?.alphatex) return void load()
  // 谱没变、小节时间变了，只更新同步点
  if (score.value) {
    applySync(score.value)
    api_.value?.updateSyncPoints()
    push()
  }
})
// 配色换了：把新颜色写进设置重画，实例和谱都不动。等一帧，新配色的 token 才生效
watch(scheme, () =>
  requestAnimationFrame(() => {
    const a = api_.value
    if (!a) return
    const resources = a.settings.display.resources
    for (const [key, value] of Object.entries(colors()) as [keyof ReturnType<typeof colors>, string][])
      resources[key] = alphaTab.model.Color.fromJson(value)!
    a.updateSettings()
    requestRender()
  }),
)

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
  api_.value?.destroy()
})
</script>

<template>
  <div class="score">
    <div v-if="state === 'ready'" class="score__tools">
      <div class="score__group" role="group" aria-label="声部">
        <button
          v-for="t in tracks"
          :key="t.index"
          type="button"
          class="chip chip--sm"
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
          class="chip chip--sm"
          :aria-pressed="forms.includes(f.value)"
          :disabled="f.value === 'tabs' && !anyStringed"
          @click="forms = toggle(forms, f.value)"
        >
          {{ f.label }}
        </button>
      </div>
      <span v-if="rendering" class="i-jannchie-loading-spinner animate-spin ink-soft" aria-label="排版中" />
      <button type="button" class="btn btn--sm btn--ghost ml-auto" @click="downloadGp">
        <span class="i-jannchie-download" aria-hidden="true" />下载 .gp
      </button>
    </div>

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
      <span class="i-jannchie-loading-spinner animate-spin ink-soft" aria-label="载入中" />
    </div>

    <div ref="surface" class="score__surface" :class="{ 'is-hidden': state !== 'ready' }" />
  </div>
</template>

<style scoped>
.score__tools {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  padding-bottom: 0.5rem;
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

/* alphaTab 的光标带很高的 z-index，关在自己的层里，滚动时不盖住顶部工具栏 */
.score__surface {
  position: relative;
  z-index: 0;
  /* 点音符是跳转，拖过去不要选中谱面上的字 */
  user-select: none;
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

/* alphaTab 的光标与高亮，跟谱面其他视图同一个蓝 */
.score :deep(.at-cursor-bar) {
  background: var(--now-soft);
}

/* 同一行里换小节，高亮滑过去；换行、重新排版时直接到位（ForwardCursorHandler.onBarMove） */
.score__surface[data-sliding] :deep(.at-cursor-bar) {
  transition: transform var(--duration-base) var(--ease);
}

.score :deep(.at-cursor-beat) {
  background: var(--now);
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

.score :deep(.at-surface) {
  cursor: pointer;
}
</style>
