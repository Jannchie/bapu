<script setup lang="ts">
import * as alphaTab from '@coderline/alphatab'
import bravuraUrl from '@coderline/alphatab/font/Bravura.woff2?url'
import soundFontUrl from '@coderline/alphatab/soundfont/sonivox.sf3?url'
import { hasOpenLayer, RButton, RPopover, RSegmented, RSelect, useSidebar, vTooltip } from '@roku-ui/vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { cursorPath, interpolate, moveTo, SynthClock, TimeCursorHandler, type Path } from '../cursor'
import { fretboardOn, isStringed, type Position } from '../fretboard'
import { colors, DEFAULT_FORMS, fonts, noteSize, paper, paperWidth, recolor, rhythmMode, saveGp, showForms, sizing, toggle, type Form } from '../score-look'
import { scheme } from '../scheme'
import { glide, scrollParent } from '../scroll'
import { useShifts, type Shift } from '../shift'
import { SmoothTime } from '../smooth'
import type { BarWarning, ScoreAudio } from '../song'
import { splitAudio } from '../split'
import { fmtTime, nextRate, RATE_OPTIONS } from '../time'
import Fretboard from './Fretboard.vue'
import ScoreTools from './ScoreTools.vue'

/**
 * 打开的 Guitar Pro 文件，或由 PDF 转成的 alphaTex（这时有 warnings：自检没通过的小节）。
 * 声音由 alphaTab 出，和扒谱用的播放引擎无关：自带的合成器，或 audio 里的录音（演奏示范、伴奏），光标跟着录音走
 */
const props = defineProps<{
  id: string
  name: string
  bytes: Uint8Array
  warnings?: BarWarning[]
  audio?: ScoreAudio[]
  /** 取一条录音，点到它时才下载 */
  loadAudio?: (id: string) => Promise<Uint8Array>
}>()
const emit = defineEmits<{ error: [e: unknown] }>()

const sidebar = useSidebar()
const surface = ref<HTMLDivElement>()
const head = ref<HTMLElement>()
const score = shallowRef<alphaTab.model.Score | null>(null)
const failed = ref('')
const shown = ref<number[]>([0])
const forms = ref<Form[]>([...DEFAULT_FORMS])

/** 左声道合成、右声道录音，用来对比 */
const SPLIT = 'split'
/** 现在出声的：'' 是合成器，SPLIT 是对比，其余是 audio 里的 id */
const source = ref('')
/** 正在准备对比用的音频 */
const splitting = ref(false)
const sources = computed(() => [
  { value: '', label: '合成' },
  ...(props.audio ?? []).map(a => ({ value: a.id, label: !isAligned(a) ? `${a.label}（未对齐）` : a.label })),
  ...(props.audio?.some(isAligned) ? [{ value: SPLIT, label: '对比' }] : []),
])
const isAligned = (a: ScoreAudio) => a.offset != null || !!a.beats
/** 出声的东西用到的录音，对比用第一条对齐了的 */
const recordingOf = (id: string) => props.audio?.find(a => (id === SPLIT ? isAligned(a) : a.id === id))
const recording = computed(() => recordingOf(source.value))
const unaligned = computed(() => !!recording.value && !isAligned(recording.value))

const st = reactive({
  ready: false, playing: false, time: 0, end: 0, bar: 0, rate: 1,
  loop: false, metronome: false, countIn: false, ranged: false,
})
/** 放到按演奏顺序的第几小节、小节内第几 tick */
const played = shallowRef({ index: 0, tick: 0 })
const volume = ref(1)
const mix = ref<{ volume: number; solo: boolean }[]>([])
/** 合成器只放显示着的轨。开着时出声的由显示决定，独奏不起作用 */
const shownOnly = ref(localStorage.getItem('bapu.shownOnly') === '1')
let api: alphaTab.AlphaTabApi | null = null

const tracks = computed(() => score.value?.tracks ?? [])
const shownTracks = computed(() => tracks.value.filter(t => shown.value.includes(t.index)))
const stringed = computed(() => shownTracks.value.filter(isStringed))
const shifts = useShifts(props.id)
const title = computed(() => score.value?.title || props.name)
const facts = computed(() => {
  const s = score.value
  const first = s?.masterBars[0]
  if (!s || !first) return ''
  return [s.artist, `♩ = ${Math.round(s.tempo)}`, `${first.timeSignatureNumerator}/${first.timeSignatureDenominator}`, `${s.masterBars.length} 小节`]
    .filter(Boolean).join(' · ')
})

/** 老格式（gp3–gp5）不记文字编码。按 UTF-8 读出乱码时换中文编码再读一次 */
function parse(settings: alphaTab.Settings) {
  const read = () => alphaTab.importer.ScoreLoader.loadScoreFromBytes(props.bytes, settings)
  const s = read()
  if (![s.title, s.artist, s.album, ...s.tracks.map(t => t.name)].some(t => t.includes('\uFFFD'))) return s
  settings.importer.encoding = 'gb18030'
  return read()
}

/** Guitar Pro 里设了密码锁的文件：乐谱本体是加密的，只有 Guitar Pro 能读。看 ZIP 末尾的目录里有没有 editLocked */
function isLocked() {
  return new TextDecoder('latin1').decode(props.bytes.subarray(-4096)).includes('editLocked')
}

/**
 * alphaTab 放连奏滑音时，目标音不再发声，连着滑两次的第二次音高也不对。
 * 生成 MIDI 时把它当成换把滑音：滑过去之后目标音准点响。谱面上的记号不变
 */
function strikeSlideTargets(load: () => void) {
  const { Legato, Shift } = alphaTab.model.SlideOutType
  const notes = (score.value?.tracks ?? []).flatMap(t => t.staves.flatMap(s => s.bars.flatMap(b => b.voices.flatMap(v => v.beats.flatMap(x => x.notes)))))
    .filter(n => n.slideOutType === Legato)
  for (const n of notes) n.slideOutType = Shift
  try {
    load()
  } finally {
    for (const n of notes) n.slideOutType = Legato
  }
}

function fit(width: number) {
  if (!api || width <= 0) return
  const [scale, padX, padY] = sizing(width)
  api.settings.display.scale = (scale * noteSize.value) / 100
  api.settings.display.padding = [padX, padY]
  api.updateSettings()
}

function render() {
  const s = score.value
  if (!api || !s) return
  for (const track of s.tracks) {
    for (const staff of track.staves) showForms(staff, forms.value)
  }
  const rhythm = rhythmMode(forms.value)
  if (api.settings.notation.rhythmMode !== rhythm) {
    api.settings.notation.rhythmMode = rhythm
    api.updateSettings()
  }
  keepPlace()
  const list = shownTracks.value
  // 换声部、形式时不重新装载 MIDI，播放位置留在原处
  if (api.score === s) api.renderTracks(list)
  else api.renderScore(s, list.map(t => t.index))
}

function mount() {
  const el = surface.value
  if (!el) return
  const a = new alphaTab.AlphaTabApi(el, {
    core: {
      useWorkers: false,
      enableLazyLoading: true,
      smuflFontSources: new Map([[alphaTab.FontFileFormat.Woff2, bravuraUrl]]),
    },
    display: { layoutMode: alphaTab.LayoutMode.Page, resources: { ...colors(paper()), ...fonts() } },
    player: {
      playerMode: alphaTab.PlayerMode.EnabledSynthesizer,
      // AudioWorklet 要单独的脚本文件，打包后找不到
      outputMode: alphaTab.PlayerOutputMode.WebAudioScriptProcessor,
      soundFont: soundFontUrl,
      enableCursor: true,
      // 音符什么时候亮由 light() 管，和竖条同一个时间
      enableElementHighlighting: false,
      enableUserInteraction: true,
      scrollElement: scrollParent(el) ?? undefined,
      // 刚打开时停在标题那里，动过播放位置才跟着滚，见 follow()
      scrollMode: alphaTab.ScrollMode.Off,
    },
  } as never)
  api = a
  cursor.onBeatCursor = place
  a.customCursorHandler = cursor
  const load = a.loadMidiForScore.bind(a)
  a.loadMidiForScore = () => strikeSlideTargets(load)
  a.resize.on(e => fit(e.newWidth))
  a.postRenderFinished.on(restorePlace)
  a.playerReady.on(() => {
    st.ready = true
    applyPlayback()
    // 这个事件之后 alphaTab 还会把位置清零，等它做完
    queueMicrotask(resume)
  })
  a.playerStateChanged.on(e => {
    const paused = st.playing && !e.stopped && e.state === alphaTab.synth.PlayerState.Paused
    st.playing = e.state === alphaTab.synth.PlayerState.Playing
    clock.reset()
    if (paused && !pending && !unaligned.value) toBeat()
  })
  a.midiLoaded.on(e => (st.end = e.endTime / 1000))
  a.playerPositionChanged.on(e => {
    st.time = e.currentTime / 1000
    st.end = e.endTime / 1000
    st.bar = bars()[barIndex(e.currentTick)]?.masterBar.index ?? 0
    const time = convert(e.currentTick, 0)
    if (e.isSeek) {
      clock.reset()
      heard = time
    } else if (st.playing) {
      clock.report(time, st.rate)
    }
    if (seeking && e.isSeek) {
      seeking = false
      reveal()
    }
  })
  a.playbackRangeChanged.on(e => (st.ranged = !!e.playbackRange))
  a.error.on(e => emit('error', e))
  try {
    const s = parse(a.settings)
    mix.value = s.tracks.map(() => ({ volume: 1, solo: false }))
    for (const t of s.tracks) if (isStringed(t)) shifts.apply(t)
    // 默认看扒谱排出的主音吉他，没有就看第一条弦乐器轨
    const solo = s.tracks.findIndex(t => t.shortName === 'solo')
    shown.value = [solo >= 0 ? solo : Math.max(0, s.tracks.findIndex(isStringed))]
    score.value = s
  } catch (e) {
    failed.value = isLocked()
      ? '作者给它加了密码锁，乐谱内容是加密的。用 Guitar Pro 打开，解锁后另存一份再拖进来'
      : e instanceof Error ? e.message : String(e)
    return
  }
  fit(el.clientWidth)
  render()
}

/** 按演奏顺序展开的小节（反复的小节出现多次） */
const bars = () => api?.tickCache?.masterBars ?? []
function barIndex(tick: number) {
  let i = 0
  const list = bars()
  while (i + 1 < list.length && list[i + 1].start <= tick) i++
  return i
}

/** 指板图用的位置。录音没和谱对齐时不知道放到了哪里 */
function position(): Position | null {
  if (unaligned.value) return null
  const { index, tick } = played.value
  const ahead = bars().slice(index, index + 5).map(b => b.masterBar.index)
  return { bar: ahead[0] ?? 0, tick, ahead }
}

type PlayedBar = ReturnType<typeof bars>[number]

/** 曲子的时间表：按演奏顺序每个小节的起点、每处变速（末尾加终点）在第几 tick、第几秒（原速） */
const timelines = new WeakMap<object, [tick: number, time: number][]>()
function timeline() {
  const cache = api?.tickCache
  if (!cache) return []
  let points = timelines.get(cache)
  if (points) return points
  points = []
  let time = 0
  let tempo = 120
  for (const bar of bars()) {
    points.push([bar.start, time])
    let tick = bar.start
    for (const change of [...bar.tempoChanges, { tick: bar.end, tempo: 0 }]) {
      time += ((change.tick - tick) / 960) * (60 / tempo)
      tick = change.tick
      tempo = change.tempo || tempo
      points.push([tick, time])
    }
  }
  timelines.set(cache, points)
  return points
}
/** 在时间表里从一栏查另一栏：0 是 tick，1 是秒 */
const convert = (value: number, from: 0 | 1) => interpolate(timeline(), value, from)

/** 第几 tick 在录音的第几秒。片段示范的开头几小节在录音之前，是负数 */
function audioTimeline({ offset, scale, beats }: ScoreAudio): [tick: number, time: number][] {
  if (!beats) return timeline().map(([tick, time]) => [tick, (offset ?? 0) + time * (scale ?? 1)])
  return bars().slice(0, beats.length).flatMap((bar, i) =>
    beats[i].map((time, k): [number, number] => [bar.start + ((bar.end - bar.start) * k) / (beats[i].length - 1), time]))
}
/** alphaTab 用的同步点：时间表里的每个点，换算成第几小节、第几遍、小节里的几成 */
function syncPoints(audio: ScoreAudio) {
  const list = bars()
  const seen = new Map<number, number>()
  const nth = list.map(({ masterBar: { index } }) => {
    const n = seen.get(index) ?? 0
    seen.set(index, n + 1)
    return n
  })
  const points: alphaTab.model.FlatSyncPoint[] = []
  let last = -1
  for (const [tick, time] of audioTimeline(audio)) {
    if (tick === last) continue
    last = tick
    const i = barIndex(tick)
    const bar = list[i]
    points.push({
      barIndex: bar.masterBar.index, barOccurence: nth[i], barPosition: (tick - bar.start) / (bar.end - bar.start), millisecondOffset: time * 1000,
    })
  }
  return points
}

/** 竖条和小节高亮的元素，alphaTab 每拍给一次；位置由 frame() 摆 */
class GpCursorHandler extends TimeCursorHandler {
  barCursor: Parameters<TimeCursorHandler['placeBarCursor']>[0] | null = null
  override placeBarCursor(...[cursor]: Parameters<TimeCursorHandler['placeBarCursor']>) {
    this.barCursor = cursor
  }
}
const cursor = new GpCursorHandler()
const clock = new SynthClock()
const audioTime = new SmoothTime()
/** 听到曲子的第几秒（原速下的秒数） */
let heard = 0

const audioTimelines = new WeakMap<object, [ScoreAudio, [number, number][]]>()
/** audioTimeline 每帧要查，按谱的时间表和录音记住 */
function heardTimeline(audio: ScoreAudio) {
  const key = timeline()
  let known = audioTimelines.get(key)
  if (known?.[0] !== audio) audioTimelines.set(key, (known = [audio, audioTimeline(audio)]))
  return known[1]
}

function hearNow() {
  if (!st.playing) return
  if (!recording.value) {
    const output = api?.player?.output as { context?: AudioContext | null } | undefined
    heard = Math.max(heard, clock.heard(st.rate, output?.context) ?? 0)
    return
  }
  const audio = audioElement()
  if (!audio || unaligned.value) return
  const t = convert(interpolate(heardTimeline(recording.value), audioTime.read(audio.currentTime, audio.playbackRate), 1), 0)
  // 小的倒退是报时的误差，大的是真的跳了
  if (t > heard || heard - t > 0.3) heard = Math.max(0, t)
}

const paths = new WeakMap<object, Map<PlayedBar, Path>>()
function pathOf(lookup: alphaTab.rendering.BoundsLookup, list: PlayedBar[], index: number) {
  let byBar = paths.get(lookup)
  if (!byBar) paths.set(lookup, (byBar = new Map()))
  const bar = list[index]
  const known = byBar.get(bar)
  const mb = lookup.findMasterBarByIndex(bar.masterBar.index)
  if (known || !mb) return known
  const starts: [number, number][] = []
  // 用演奏时的起点：装饰音、摇摆节奏和谱面上写的位置不同
  for (let slot = bar.firstBeat; slot; slot = slot.nextBeat) {
    for (const { beat, playbackStart } of slot.highlightedBeats) {
      const at = beat.voice.bar.index === mb.index && playbackStart === slot.start ? lookup.findBeat(beat) : null
      if (at) starts.push([slot.start, at.onNotesX])
    }
  }
  const next = list[index + 1]?.masterBar.index
  const path = cursorPath(lookup, mb, starts, bar.end - bar.start, next)
  byBar.set(bar, path)
  return path
}

/** 正在响的拍，和它亮着的音符 */
let lit: { slot: unknown; lookup: unknown; elements: Element[] } = { slot: null, lookup: null, elements: [] }
function light(slot: PlayedBar['firstBeat'], lookup: unknown) {
  if (lit.slot === slot && lit.lookup === lookup) return
  for (const el of lit.elements) el.classList.remove('at-highlight')
  // alphaTab 给每一拍的图形加了 b + id 的 class
  const elements = slot?.highlightedBeats.flatMap(({ beat }) => [...surface.value?.getElementsByClassName(`b${beat.id}`) ?? []]) ?? []
  for (const el of elements) el.classList.add('at-highlight')
  lit = { slot, lookup, elements }
}

let frameId = 0
/** 每帧：竖条、小节高亮、亮着的音符都按听到的时间摆 */
function frame() {
  frameId = requestAnimationFrame(frame)
  hearNow()
  place()
}
function place() {
  const list = bars()
  const lookup = api?.boundsLookup
  if (!list.length || !lookup) return
  const at = convert(heard, 1)
  const index = barIndex(at)
  const bar = list[index]
  const tick = Math.max(0, at - bar.start)
  if (played.value.index !== index || played.value.tick !== tick) played.value = { index, tick }
  const mb = lookup.findMasterBarByIndex(bar.masterBar.index)
  const path = pathOf(lookup, list, index)
  if (!mb || !path) return
  if (cursor.beatCursor) moveTo(cursor.beatCursor, mb, interpolate(path, tick))
  const v = mb.visualBounds
  cursor.barCursor?.setBounds(v.x, v.y, v.w, v.h)
  let slot = st.playing && !unaligned.value ? bar.firstBeat : null
  while (slot && slot.end <= tick) slot = slot.nextBeat
  light(slot, lookup)
}

const recordings = new Map<string, Uint8Array>()
/** 换声音前的位置、选段和是否在放，新的播放器就绪后接上 */
let pending: { tick: number; range: alphaTab.synth.PlaybackRange | null; playing: boolean } | null = null
/** 第几次换声音：录音还在下载、对比还在合成时又点了别的，以后点的为准 */
let wanted = 0
/**
 * 暂停后停在正在响的那一拍开头，接着放时这个音重新响。
 * alphaTab 自己也会这么对，但有的拍它查不到就回到曲首，反复的小节总回到第一遍
 */
function toBeat() {
  const { index, tick } = played.value
  const bar = bars()[index]
  if (!api || !bar) return
  let slot = bar.firstBeat
  while (slot?.nextBeat && slot.nextBeat.start <= tick) slot = slot.nextBeat
  api.tickPosition = bar.start + (slot?.start ?? 0)
}
/** 停下，记住位置，重新装好声音后由 resume 接上 */
function hold() {
  if (!api) return
  pending ??= { tick: api.tickPosition, range: api.playbackRange, playing: st.playing }
  api.pause()
  st.ready = false
}
/** 换出声的东西：合成器、一条录音或对比。从原来的位置接着放 */
async function setSource(id: string) {
  const s = score.value
  const audio = recordingOf(id)
  if (!api || !s) return
  const request = ++wanted
  const outdated = () => !api || wanted !== request
  let file: Uint8Array | null | undefined
  splitting.value = id === SPLIT
  try {
    // 下载、合成时原来的声音照常放
    if (audio && props.loadAudio && !recordings.has(audio.id)) recordings.set(audio.id, await props.loadAudio(audio.id))
    if (outdated()) return
    file = audio && recordings.get(audio.id)
    if (audio && file && id === SPLIT) {
      const volumes = loudnesses()
      splitWith = String(volumes)
      const times = audioTimeline(audio)
      file = await splitAudio(api, s, {
        recording: file, volumes, timeOf: tick => interpolate(times, tick, 0), around: strikeSlideTargets, cancelled: outdated,
      })
    }
  } catch (e) {
    emit('error', e)
    return
  } finally {
    if (wanted === request) splitting.value = false
  }
  if (outdated() || (source.value === id && id !== SPLIT)) return
  hold()
  source.value = id
  s.backingTrack = undefined
  if (audio && file) {
    s.applyFlatSyncPoints(syncPoints(audio))
    s.backingTrack = new alphaTab.model.BackingTrack()
    s.backingTrack.rawAudioFile = file
  }
  const mode = audio ? alphaTab.PlayerMode.EnabledBackingTrack : alphaTab.PlayerMode.EnabledSynthesizer
  api.settings.player.playerMode = mode
  api.updateSettings()
  api.loadMidiForScore()
}

const audioElement = () => (api?.player?.output as { audioElement?: HTMLAudioElement } | undefined)?.audioElement

function resume() {
  if (!api || !pending || !st.ready) return
  const audio = source.value ? audioElement() : undefined
  // 录音的时长还不知道，没法判断位置在不在录音里
  if (audio && audio.readyState < HTMLMediaElement.HAVE_METADATA) {
    audio.addEventListener('loadedmetadata', resume, { once: true })
    return
  }
  const { tick, range, playing } = pending
  pending = null
  if (range) api.playbackRange = range
  api.tickPosition = tick
  // 片段示范没录到这里：从录音开头放
  if (audio && audio.currentTime >= audio.duration - 0.1) audio.currentTime = 0
  if (!playing) return
  follow()
  // 接着放，不再数预备拍
  api.countInVolume = 0
  api.play()
  if (!source.value) api.countInVolume = st.countIn ? 1 : 0
}

/** 播放器换了以后，把界面上的设置重新告诉它 */
function applyPlayback() {
  if (!api) return
  api.playbackSpeed = st.rate
  api.isLooping = st.loop
  api.masterVolume = volume.value
  if (source.value) {
    const audio = audioElement()
    // 片段示范比谱短：录音放完就停，alphaTab 只在谱走完时停
    if (audio) audio.onended = () => api?.pause()
    return
  }
  api.metronomeVolume = st.metronome ? 1 : 0
  api.countInVolume = st.countIn ? 1 : 0
  tracks.value.forEach((t, i) => api?.changeTrackVolume([t], mix.value[i].volume))
  applyAudible()
}

/** 一条轨实际放多响，不出声是 0 */
function loudness(i: number) {
  const solo = mix.value.some(m => m.solo)
  const audible = shownOnly.value ? shownTracks.value.includes(tracks.value[i]) : !solo || mix.value[i].solo
  return audible ? mix.value[i].volume : 0
}
const loudnesses = () => tracks.value.map((_, i) => loudness(i))
/** 对比用的音频是按哪些音量合成的 */
let splitWith = ''
/** 对比的声音是合成好的，各轨音量变了要重新合成 */
function refreshSplit() {
  if ((source.value === SPLIT || splitting.value) && splitWith !== String(loudnesses())) setSource(SPLIT)
}

/** 哪些轨出声 */
function applyAudible() {
  refreshSplit()
  if (!api || source.value) return
  // 有的轨共用 MIDI 通道，先全部取消再设，免得后面的轨把前面的取消掉
  api.changeTrackSolo(tracks.value, false)
  api.changeTrackSolo(shownOnly.value ? shownTracks.value : tracks.value.filter((_, i) => mix.value[i].solo), true)
}

/** 谱面跟着光标滚，当前行停在粘住的页头下面 */
function follow() {
  if (!api) return
  const player = api.settings.player
  player.scrollOffsetY = -((head.value?.offsetHeight ?? 0) + 12)
  const mode = unaligned.value ? alphaTab.ScrollMode.Off : alphaTab.ScrollMode.Continuous
  if (player.scrollMode === mode) return
  player.scrollMode = mode
  api.updateSettings()
}
/** 拖了进度条，等播放器换算出新位置 */
let seeking = false
/** 暂停时跳转 alphaTab 只挪光标不滚，自己滚到那一行 */
function reveal() {
  if (st.playing || !api || !surface.value) return
  const row = api.boundsLookup?.findMasterBarByIndex(st.bar)?.realBounds
  if (!row) return
  const scroller = scrollParent(surface.value)
  const top = surface.value.getBoundingClientRect().top - scroller.getBoundingClientRect().top
  glide(scroller, scroller.scrollTop + top + row.y + api.settings.player.scrollOffsetY)
}

/** 版面变了、还没重排好时：眼前那一行的第一个小节，和它离页头的距离 */
let kept: { bar: number; offset: number } | null = null
const shownTop = () => (head.value?.getBoundingClientRect().bottom ?? 0) - (surface.value?.getBoundingClientRect().top ?? 0)
/** 重排之前记住眼前是哪一行：竖条那一行露着就用它，不然用最上面那一行。谱面开头还露着时不用管 */
function keepPlace() {
  const lookup = api?.boundsLookup
  if (!lookup || !surface.value || kept) return
  const top = shownTop()
  if (top <= 0) return
  const bottom = top + scrollParent(surface.value).clientHeight
  const systems = lookup.staffSystems
  const current = systems.find(s => s.bars.some(b => b.index === st.bar))
  const row = current && current.visualBounds.y >= top && current.visualBounds.y < bottom
    ? current
    : systems.find(s => s.visualBounds.y + s.visualBounds.h > top)
  if (row) kept = { bar: current === row ? st.bar : row.bars[0].index, offset: row.visualBounds.y - top }
}
/** 重排之后把那一行放回原处 */
function restorePlace() {
  const row = kept && api?.boundsLookup?.findMasterBarByIndex(kept.bar)?.staffSystemBounds
  if (kept && row && surface.value) scrollParent(surface.value).scrollTop += row.visualBounds.y - shownTop() - kept.offset
  kept = null
}
function playPause() {
  if (!st.playing) follow()
  api?.playPause()
}
/** 跳到别处，谱面跟过去 */
function jump(move: (a: alphaTab.AlphaTabApi) => void) {
  if (!api) return
  follow()
  seeking = true
  move(api)
}
function step(d: number) {
  if (!api) return
  const list = bars()
  const to = list[Math.max(0, Math.min(list.length - 1, barIndex(api.tickPosition) + d))]
  if (to) jump(a => (a.tickPosition = to.start))
}
function toBar(number: number) {
  const to = bars().find(b => b.masterBar.index === number - 1)
  if (to) jump(a => (a.tickPosition = to.start))
}
function downloadGp() {
  if (!api || !score.value) return
  // 录音不写进文件，几 MB 而且不是谱的一部分
  const track = score.value.backingTrack
  score.value.backingTrack = undefined
  saveGp(score.value, api.settings, props.name)
  score.value.backingTrack = track
}
function seek(e: Event) {
  const time = Number((e.target as HTMLInputElement).value) * 1000
  jump(a => (a.timePosition = time))
}
function changeShift(track: alphaTab.model.Track, shift: Shift) {
  const resound = shifts.set(track, shift)
  render()
  if (resound && (source.value === SPLIT || splitting.value)) setSource(SPLIT)
  // 只换把位时声音不变，不用打断播放；放录音时等换回合成器再装
  if (!resound || source.value) return
  hold()
  api?.loadMidiForScore()
}
function clearRange() {
  if (!api) return
  api.playbackRange = null
  api.clearPlaybackRangeHighlight()
}

const rate = computed<string | null>({ get: () => String(st.rate), set: v => (st.rate = Number(v)) })
function stepRate(d: number) {
  st.rate = nextRate(st.rate, d)
}

function setVolume(i: number) {
  api?.changeTrackVolume([tracks.value[i]], mix.value[i].volume)
}
function setSolo(i: number) {
  mix.value[i].solo = !mix.value[i].solo
  applyAudible()
}

watch(volume, v => api && (api.masterVolume = v))
watch(() => st.rate, v => api && (api.playbackSpeed = v))
watch(() => st.loop, v => api && (api.isLooping = v))
watch(() => st.metronome, v => api && !source.value && (api.metronomeVolume = v ? 1 : 0))
watch(() => st.countIn, v => api && !source.value && (api.countInVolume = v ? 1 : 0))
watch([shown, forms], render)
watch([shown, shownOnly], applyAudible)
watch(shownOnly, v => localStorage.setItem('bapu.shownOnly', v ? '1' : '0'))
watch(noteSize, () => {
  fit(surface.value?.clientWidth ?? 0)
  render()
})
// 纸宽变了 alphaTab 自己会重排，这里只记住位置
watch(paperWidth, keepPlace)
watch(scheme, () => {
  if (!api) return
  recolor(api.settings)
  api.updateSettings()
  render()
})

function onKey(e: KeyboardEvent) {
  const el = e.target as HTMLElement
  if (hasOpenLayer() || e.ctrlKey || e.metaKey || e.altKey || el.closest('select, textarea, [role="combobox"]')) return
  if (e.code === 'Space') playPause()
  else if (e.code === 'ArrowLeft') step(-1)
  else if (e.code === 'ArrowRight') step(1)
  else if (e.code === 'BracketLeft') stepRate(-1)
  else if (e.code === 'BracketRight') stepRate(1)
  else return
  e.preventDefault()
  e.stopPropagation()
}

onMounted(() => {
  mount()
  frameId = requestAnimationFrame(frame)
  window.addEventListener('keydown', onKey, true)
})
onBeforeUnmount(() => {
  cancelAnimationFrame(frameId)
  window.removeEventListener('keydown', onKey, true)
  api?.destroy()
  api = null
})
</script>

<template>
  <main class="shell__panel">
    <div class="page">
      <div ref="head" class="page-top">
        <header class="page-header">
          <div class="page-header__title flex-[1_1_16rem]">
            <RButton class="shell__menu" icon="i-jannchie-menu" label="曲库" size="sm" @click="sidebar.show()" />
            <div class="min-w-0">
              <h1 class="page-title truncate">{{ title }}</h1>
              <p class="num m-0 text-xs text-text-3">{{ facts }}</p>
            </div>
          </div>
          <div v-if="score" class="page-header__actions">
            <RPopover v-if="warnings?.length" align="end">
              <template #trigger="{ toggle: open, attrs }">
                <RButton size="sm" icon="i-jannchie-alert-triangle" v-bind="attrs" @click="open"><span class="num">{{ warnings.length }}</span> 小节待核对</RButton>
              </template>
              <ul class="gp-warnings">
                <li v-for="w in warnings" :key="w.bar">
                  <button type="button" @click="toBar(w.bar)"><span class="num">{{ w.bar }}</span>{{ w.text }}</button>
                </li>
              </ul>
            </RPopover>
            <RButton size="sm" icon="i-jannchie-download" @click="downloadGp">下载 .gp</RButton>
          </div>
        </header>
        <div v-if="score" class="page-toolbar flex-wrap">
          <div class="flex flex-wrap gap-1" role="group" aria-label="声部">
            <button v-for="t in tracks" :key="t.index" type="button" class="chip" :aria-pressed="shown.includes(t.index)" @click="shown = toggle(shown, t.index)">
              {{ t.name || `音轨 ${t.index + 1}` }}
            </button>
          </div>
          <span class="h-4 w-px bg-line" aria-hidden="true" />
          <ScoreTools v-model:forms="forms" :stringed="stringed" :shifts="shifts" :recorded="!!source" :host="surface?.parentElement" @shift="changeShift" />
        </div>
      </div>
      <div class="page-body">
        <div v-if="failed" class="empty-state">
          <span class="empty-icon empty-icon--danger"><span class="i-jannchie-alert-triangle" aria-hidden="true" /></span>
          <p class="empty-title">这个文件读不出来</p>
          <p class="empty-text">{{ failed }}</p>
        </div>
        <div v-show="!failed" class="score-paper-host" :class="{ 'gp--unaligned': unaligned }" :data-paper="paperWidth"><div ref="surface" class="score-paper" /></div>
        <Fretboard v-if="score && fretboardOn" :tracks="shownTracks" :position="position" :playing="st.playing" />
      </div>
    </div>
  </main>

  <footer class="shell__bottom gp-deck">
    <RButton
      :icon="st.playing ? 'i-jannchie-fill-pause' : 'i-jannchie-fill-play'" :label="`${st.playing ? '暂停' : '播放'}（空格）`"
      variant="primary" size="lg" round :disabled="!st.ready || !score" @click="playPause"
    />
    <div class="whitespace-nowrap text-xs">
      <div class="num text-sm font-medium">{{ fmtTime(st.time) }}<span class="text-xs text-text-3 font-normal"> / {{ fmtTime(st.end) }}</span></div>
      <span class="text-text-3">小节</span> <span class="num">{{ st.bar + 1 }}</span>
    </div>
    <input
      class="slider gp-deck__seek" type="range" min="0" :max="st.end || 1" step="0.01" :value="st.time" aria-label="播放位置"
      :style="{ '--value': `${st.end ? (st.time / st.end) * 100 : 0}%` }" @input="seek"
    />
    <div class="flex flex-wrap items-center gap-1">
      <!-- 放在最左边：出现时不把别的按钮挤开 -->
      <button v-if="st.ranged" type="button" class="chip" @click="clearRange">取消选段</button>
      <span v-if="splitting" class="text-xs text-text-3" role="status">正在合成…</span>
      <RSegmented v-if="audio?.length" v-tooltip="sources.some(s => s.value === SPLIT) ? '对比：左声道合成，右声道原曲' : ''" :model-value="source" :options="sources" label="声音" size="sm" @update:model-value="v => setSource(v ?? '')" />
      <RSelect v-model="rate" v-tooltip="'播放速度，不变调（[ 慢一档，] 快一档）'" :options="RATE_OPTIONS" label="播放速度" :set="st.rate !== 1" size="sm" align="end" />
      <button v-tooltip="'在谱面上拖选一段，只循环这一段'" type="button" class="chip" :aria-pressed="st.loop" @click="st.loop = !st.loop">循环</button>
      <button type="button" class="chip" :aria-pressed="st.countIn" :disabled="!!source" @click="st.countIn = !st.countIn">预备拍</button>
      <button v-tooltip="'节拍器'" type="button" class="chip" :aria-pressed="st.metronome" :disabled="!!source" @click="st.metronome = !st.metronome">
        <span class="i-jannchie-metronome" aria-label="节拍器" />
      </button>
      <RPopover align="end">
        <template #trigger="{ toggle: open, attrs }">
          <RButton icon="i-jannchie-volume" label="音量" size="sm" :disabled="!score" v-bind="attrs" @click="open" />
        </template>
        <div class="max-h-[60vh] w-80 overflow-y-auto px-3 py-2">
          <div v-if="source" class="gp-mix">
            <span class="truncate">{{ source === SPLIT ? '总音量' : recording?.label }}</span>
            <input
              v-model.number="volume" class="slider" type="range" min="0" max="1" step="0.01" :aria-label="source === SPLIT ? '总音量' : '录音音量'"
              :style="{ '--value': `${volume * 100}%` }"
            />
          </div>
          <button v-if="(!source || source === SPLIT) && tracks.length > 1" type="button" class="chip my-1" :aria-pressed="shownOnly" @click="shownOnly = !shownOnly">只放显示的轨</button>
          <div v-for="(m, i) in source && source !== SPLIT ? [] : mix" :key="i" class="gp-mix">
            <span class="truncate">{{ tracks[i]?.name || `音轨 ${i + 1}` }}</span>
            <input
              v-model.number="m.volume" class="slider" type="range" min="0" max="1.5" step="0.01" :aria-label="`${tracks[i]?.name}音量`"
              :style="{ '--value': `${(m.volume / 1.5) * 100}%` }" @input="setVolume(i)" @change="refreshSplit"
            />
            <button type="button" class="chip" :aria-pressed="m.solo" :disabled="shownOnly" @click="setSolo(i)">独奏</button>
          </div>
        </div>
      </RPopover>
    </div>
  </footer>
</template>

<style scoped>
.score-paper :deep(.at-selection div) {
  background: var(--now-soft);
}

/* 录音没和谱对齐：光标走的位置是错的，不显示 */
.gp--unaligned :deep(.at-cursors) {
  visibility: hidden;
}

.gp--unaligned :deep(.at-highlight *) {
  fill: inherit;
  stroke: inherit;
}

.score-paper-host:not(.gp--unaligned) :deep(.at-highlight *) {
  fill: var(--now);
  stroke: var(--now);
}

.gp-deck {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem 1.25rem;
  align-items: center;
  min-height: 4.5rem;
  padding: 0.5rem 1rem;
}

.gp-deck__seek {
  flex: 1 1 10rem;
  min-width: 0;
}

.gp-warnings {
  width: 20rem;
  max-height: 60vh;
  padding: 0.375rem;
  margin: 0;
  overflow-y: auto;
  font-size: 0.8125rem;
  list-style: none;
}

.gp-warnings button {
  display: grid;
  grid-template-columns: 2.5rem 1fr;
  width: 100%;
  padding: 0.375rem 0.5rem;
  color: inherit;
  text-align: left;
  cursor: pointer;
  background: none;
  border: 0;
  border-radius: var(--radius-md, 6px);
}

.gp-warnings button:hover {
  background: var(--now-soft);
}

.gp-mix {
  display: grid;
  grid-template-columns: 7rem 1fr auto;
  gap: 0.625rem;
  align-items: center;
  min-height: 2rem;
  font-size: 0.8125rem;
}
</style>
