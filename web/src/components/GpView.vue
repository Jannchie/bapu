<script setup lang="ts">
import * as alphaTab from '@coderline/alphatab'
import bravuraUrl from '@coderline/alphatab/font/Bravura.woff2?url'
import soundFontUrl from '@coderline/alphatab/soundfont/sonivox.sf3?url'
import { hasOpenLayer, RButton, RPopover, RSegmented, RSelect, useSidebar, vTooltip } from '@roku-ui/vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { api as server, type BarWarning, type ScoreAudio } from '../api'
import { fmtTime } from '../clock'
import { fretboardOn, isStringed, type Position } from '../fretboard'
import { nextRate, RATE_OPTIONS } from '../engine'
import { colors, DEFAULT_FORMS, FORMS, fonts, paper, recolor, rhythmMode, saveGp, showForms, sizing, toggle, type Form } from '../score-look'
import { scheme } from '../scheme'
import { glide, scrollParent } from '../scroll'
import Fretboard from './Fretboard.vue'

/**
 * 打开的 Guitar Pro 文件，或由 PDF 转成的 alphaTex（这时有 warnings：自检没通过的小节）。
 * 声音由 alphaTab 出，和扒谱用的播放引擎无关：自带的合成器，或 audio 里的录音（演奏示范、伴奏），光标跟着录音走
 */
const props = defineProps<{ id: string; name: string; bytes: Uint8Array; warnings?: BarWarning[]; audio?: ScoreAudio[] }>()
const emit = defineEmits<{ error: [e: unknown] }>()

const sidebar = useSidebar()
const surface = ref<HTMLDivElement>()
const head = ref<HTMLElement>()
const score = shallowRef<alphaTab.model.Score | null>(null)
const failed = ref('')
const shown = ref<number[]>([0])
const forms = ref<Form[]>([...DEFAULT_FORMS])

/** 现在出声的：'' 是合成器，其余是 audio 里的 id */
const source = ref('')
const sources = computed(() => [
  { value: '', label: '合成' },
  ...(props.audio ?? []).map(a => ({ value: a.id, label: a.offset == null ? `${a.label}（未对齐）` : a.label })),
])
const recording = computed(() => props.audio?.find(a => a.id === source.value))
const unaligned = computed(() => !!recording.value && recording.value.offset == null)

const st = reactive({
  ready: false, playing: false, time: 0, end: 0, bar: 0, rate: 1,
  loop: false, metronome: false, countIn: false, ranged: false,
})
/** 放到按演奏顺序的第几小节、小节内第几 tick */
const played = shallowRef({ index: 0, tick: 0 })
const volume = ref(1)
const mix = ref<{ volume: number; solo: boolean }[]>([])
let api: alphaTab.AlphaTabApi | null = null

const tracks = computed(() => score.value?.tracks ?? [])
const shownTracks = computed(() => tracks.value.filter(t => shown.value.includes(t.index)))
const anyStringed = computed(() => shownTracks.value.some(isStringed))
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
  api.settings.display.scale = scale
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
      enableUserInteraction: true,
      scrollElement: scrollParent(el) ?? undefined,
      // 刚打开时停在标题那里，动过播放位置才跟着滚，见 follow()
      scrollMode: alphaTab.ScrollMode.Off,
    },
  } as never)
  api = a
  const load = a.loadMidiForScore.bind(a)
  a.loadMidiForScore = () => strikeSlideTargets(load)
  a.resize.on(e => fit(e.newWidth))
  a.playerReady.on(() => {
    st.ready = true
    applyPlayback()
    // 这个事件之后 alphaTab 还会把位置清零，等它做完
    queueMicrotask(resume)
  })
  a.playerStateChanged.on(e => (st.playing = e.state === alphaTab.synth.PlayerState.Playing))
  a.midiLoaded.on(e => (st.end = e.endTime / 1000))
  a.playerPositionChanged.on(e => {
    st.time = e.currentTime / 1000
    st.end = e.endTime / 1000
    const index = barIndex(e.currentTick)
    const at = bars()[index]
    st.bar = at?.masterBar.index ?? 0
    played.value = { index, tick: Math.max(0, e.currentTick - (at?.start ?? 0)) }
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
    // 默认看第一条弦乐器轨
    shown.value = [Math.max(0, s.tracks.findIndex(isStringed))]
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

/** 每个小节（反复的按演奏顺序展开）的起点落在录音的哪里。片段示范的开头几小节在录音之前，是负数 */
function syncPoints({ offset, scale }: ScoreAudio) {
  const seen = new Map<number, number>()
  const points: alphaTab.model.FlatSyncPoint[] = []
  let time = 0
  let tempo = 120
  const add = (barIndex: number, barPosition: number, barOccurence: number) =>
    points.push({ barIndex, barPosition, barOccurence, millisecondOffset: ((offset ?? 0) + time * scale) * 1000 })
  for (const bar of bars()) {
    const index = bar.masterBar.index
    const nth = seen.get(index) ?? 0
    seen.set(index, nth + 1)
    add(index, 0, nth)
    let tick = bar.start
    for (const change of [...bar.tempoChanges, { tick: bar.end, tempo: 0 }]) {
      time += ((change.tick - tick) / 960) * (60 / tempo)
      tick = change.tick
      tempo = change.tempo || tempo
    }
    if (bar === bars().at(-1)) add(index, 1, nth)
  }
  return points
}

const recordings = new Map<string, Uint8Array>()
/** 换声音前的位置、选段和是否在放，新的播放器就绪后接上 */
let pending: { tick: number; range: alphaTab.synth.PlaybackRange | null; playing: boolean } | null = null
/** 最后一次点的声音：录音还在下载时又点了别的，以后点的为准 */
let wanted = ''
/** 换出声的东西：合成器或一条录音。从原来的位置接着放 */
async function setSource(id: string) {
  const s = score.value
  const audio = props.audio?.find(a => a.id === id)
  if (!api || !s) return
  wanted = id
  try {
    // 下载时原来的声音照常放
    if (audio && !recordings.has(id)) recordings.set(id, await server.scoreAudio(props.id, id))
  } catch (e) {
    emit('error', e)
    return
  }
  if (!api || wanted !== id || source.value === id) return
  pending ??= { tick: api.tickPosition, range: api.playbackRange, playing: st.playing }
  api.pause()
  st.ready = false
  source.value = id
  s.backingTrack = undefined
  if (audio) {
    s.applyFlatSyncPoints(syncPoints(audio))
    s.backingTrack = new alphaTab.model.BackingTrack()
    s.backingTrack.rawAudioFile = recordings.get(id)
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
  tracks.value.forEach((t, i) => {
    api?.changeTrackVolume([t], mix.value[i].volume)
    api?.changeTrackSolo([t], mix.value[i].solo)
  })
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
function playPause() {
  if (!st.playing) follow()
  api?.playPause()
}
function step(d: number) {
  if (!api) return
  const list = bars()
  const to = list[Math.max(0, Math.min(list.length - 1, barIndex(api.tickPosition) + d))]
  if (!to) return
  follow()
  seeking = true
  api.tickPosition = to.start
}
function toBar(number: number) {
  const to = bars().find(b => b.masterBar.index === number - 1)
  if (!api || !to) return
  follow()
  seeking = true
  api.tickPosition = to.start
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
  if (!api) return
  follow()
  seeking = true
  api.timePosition = Number((e.target as HTMLInputElement).value) * 1000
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
  api?.changeTrackSolo([tracks.value[i]], mix.value[i].solo)
}

watch(volume, v => api && (api.masterVolume = v))
watch(() => st.rate, v => api && (api.playbackSpeed = v))
watch(() => st.loop, v => api && (api.isLooping = v))
watch(() => st.metronome, v => api && !source.value && (api.metronomeVolume = v ? 1 : 0))
watch(() => st.countIn, v => api && !source.value && (api.countInVolume = v ? 1 : 0))
watch([shown, forms], render)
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
  window.addEventListener('keydown', onKey, true)
})
onBeforeUnmount(() => {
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
          <div class="flex gap-1" role="group" aria-label="形式">
            <button
              v-for="f in FORMS" :key="f.value" type="button" class="chip" :aria-pressed="forms.includes(f.value)"
              :disabled="f.value === 'tabs' && !anyStringed" @click="forms = toggle(forms, f.value)"
            >
              {{ f.label }}
            </button>
          </div>
          <button type="button" class="chip" :aria-pressed="fretboardOn && anyStringed" :disabled="!anyStringed" @click="fretboardOn = !fretboardOn">指板</button>
        </div>
      </div>
      <div class="page-body">
        <div v-if="failed" class="empty-state">
          <span class="empty-icon empty-icon--danger"><span class="i-jannchie-alert-triangle" aria-hidden="true" /></span>
          <p class="empty-title">这个文件读不出来</p>
          <p class="empty-text">{{ failed }}</p>
        </div>
        <div v-show="!failed" class="score-paper-host" :class="{ 'gp--unaligned': unaligned }"><div ref="surface" class="score-paper" /></div>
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
      <RSegmented v-if="audio?.length" :model-value="source" :options="sources" label="声音" size="sm" @update:model-value="v => setSource(v ?? '')" />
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
            <span class="truncate">{{ recording?.label }}</span>
            <input
              v-model.number="volume" class="slider" type="range" min="0" max="1" step="0.01" aria-label="录音音量"
              :style="{ '--value': `${volume * 100}%` }"
            />
          </div>
          <div v-for="(m, i) in source ? [] : mix" :key="i" class="gp-mix">
            <span class="truncate">{{ tracks[i]?.name || `音轨 ${i + 1}` }}</span>
            <input
              v-model.number="m.volume" class="slider" type="range" min="0" max="1.5" step="0.01" :aria-label="`${tracks[i]?.name}音量`"
              :style="{ '--value': `${(m.volume / 1.5) * 100}%` }" @input="setVolume(i)"
            />
            <button type="button" class="chip" :aria-pressed="m.solo" @click="setSolo(i)">独奏</button>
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
