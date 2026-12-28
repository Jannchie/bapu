<script setup lang="ts">
import { hasOpenLayer, RButton, RPopover, RSegmented, RSelect, vTooltip } from '@roku-ui/vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Analysis } from '../api'
import { fmtTime, nextRate, RATE_OPTIONS } from 'bapu-player/time'
import { barAt, now } from '../clock'
import { engine, isMidi, partOf, PRESETS, type Preset, type TrackState } from '../engine'

defineOptions({ name: 'PlaybackTransport' })
const props = defineProps<{ analysis: Analysis | null }>()
const st = engine.state

/** 变速播放（不变调）：[ ] 键一档一档调 */
const rate = computed<string | null>({
  get: () => String(st.rate),
  set: v => engine.setRate(Number(v)),
})
function stepRate(d: number) {
  engine.setRate(nextRate(st.rate, d))
}

const barLabel = computed(() => {
  if (!props.analysis) return '–'
  const i = barAt(props.analysis.bars, now.value)
  if (i < 0) return '–'
  const b = props.analysis.bars[i]
  return b.pickup ? '弱起' : String(b.index + (props.analysis.bars[0].pickup ? 0 : 1))
})

const chordLabel = computed(() => {
  const a = props.analysis
  if (!a) return ''
  const c = a.chords.find(c => c.start <= now.value && now.value < c.end)
  return c && c.root !== null ? c.symbol : ''
})

// 拖动时进度条跟着指针走，松手才真正 seek 一次之外，拖动中也实时 seek（听得见在哪）
const scrubbing = ref<number | null>(null)
const shown = computed(() => scrubbing.value ?? now.value)
const progress = computed(() => (st.duration ? shown.value / st.duration : 0))

function scrub(e: PointerEvent) {
  if (!st.duration) return
  const el = e.currentTarget as HTMLElement
  const at = (ev: PointerEvent) => {
    const r = el.getBoundingClientRect()
    return Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)) * st.duration
  }
  const move = (ev: PointerEvent) => {
    scrubbing.value = at(ev)
    engine.seek(scrubbing.value)
  }
  move(e)
  el.setPointerCapture(e.pointerId)
  el.onpointermove = move
  el.onpointerup = el.onpointercancel = () => {
    el.onpointermove = null
    scrubbing.value = null
  }
}

function seekKey(e: KeyboardEvent) {
  const step = e.shiftKey ? 10 : 5
  if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
    // ←→ 在窗口上是跳小节，在进度条上按秒走；不让它冒泡成跳小节
    e.preventDefault()
    e.stopPropagation()
    engine.seek(engine.time() + (e.key === 'ArrowLeft' ? -step : step))
  }
}

/** 进度条上的小节刻度：4 的倍数个小节一道，整条不超过 16 道 */
const ticks = computed(() => {
  const a = props.analysis
  if (!a || !st.duration) return []
  const step = 4 * Math.max(1, Math.ceil(a.bars.length / 64))
  return a.bars.filter((b, i) => !b.pickup && i > 0 && i % step === 0).map(b => (b.time / st.duration) * 100)
})

const groups = computed(() => {
  const stems = st.tracks.filter(t => !isMidi(t.id) && t.id !== 'click')
  const midi = st.tracks.filter(t => isMidi(t.id))
  const click = st.tracks.filter(t => t.id === 'click')
  return [
    { id: 'audio', label: '音频', tracks: stems },
    { id: 'midi', label: 'MIDI', tracks: midi },
    { id: 'click', label: '', tracks: click },
  ].filter(g => g.tracks.length)
})

const onIds = () => engine.onIds()

/** 独奏之前开着的轨：再点一次独奏中的那一轨就回到这一组。换曲、点预设、多选之后作废 */
const beforeSolo = ref<string[] | null>(null)

/**
 * 单击独奏这一轨（只听它）；独奏中再点它，回到独奏前的组合。按住 Ctrl / ⌘ / Shift 是多选：只开关这一轨。
 * 节拍器只是开关。
 */
function pick(t: TrackState, e: MouseEvent) {
  if (t.id === 'click' || e.ctrlKey || e.metaKey || e.shiftKey) {
    t.on = !t.on
    engine.applyMix()
    if (t.id !== 'click') beforeSolo.value = null
  } else if (beforeSolo.value && onIds().join() === t.id) {
    unsolo()
  } else {
    beforeSolo.value ??= onIds()
    engine.setOn([t.id])
  }
}

function unsolo() {
  if (!beforeSolo.value) return
  engine.setOn(beforeSolo.value)
  beforeSolo.value = null
}

watch(() => st.tracks.map(t => t.id).join(), () => {
  beforeSolo.value = null
  swapped = null
})

/** 原声 / MIDI：正在听的声部整体换成另一种来源，独奏也跟着换（独奏人声分轨 → 独奏人声 MIDI） */
const canSwitch = computed(() => st.tracks.some(t => isMidi(t.id)) && st.tracks.some(t => !isMidi(t.id) && t.id !== 'click'))
const sideOptions: { value: 'audio' | 'midi'; label: string }[] = [
  { value: 'audio', label: '原声' },
  { value: 'midi', label: 'MIDI' },
]
const side = computed<'audio' | 'midi' | null>({
  get: () => {
    const s = engine.side()
    return s === 'audio' || s === 'midi' ? s : null
  },
  set: to => to && switchSide(to),
})

/**
 * 上一次换来源前后的样子。换过去再换回来时原样恢复，不重新推算：
 * 独奏主唱换成人声 MIDI，换回来还是主唱，不会变成主唱 + 和声
 */
type Snapshot = { on: string[]; beforeSolo: string[] | null }
let swapped: { from: Snapshot; to: Snapshot } | null = null
const sameSet = (a: string[], b: string[]) => a.length === b.length && a.every(x => b.includes(x))

function switchSide(to: 'audio' | 'midi') {
  const now = { on: onIds(), beforeSolo: beforeSolo.value }
  if (swapped && sameSet(now.on, swapped.to.on) && engine.sideOf(swapped.from.on) === to) {
    engine.setOn(swapped.from.on)
    beforeSolo.value = swapped.from.beforeSolo
    swapped = { from: swapped.to, to: swapped.from }
    return
  }
  if (beforeSolo.value) beforeSolo.value = engine.toSide(beforeSolo.value, to)
  engine.setOn(engine.toSide(now.on, to))
  swapped = { from: now, to: { on: onIds(), beforeSolo: beforeSolo.value } }
}

/** 正在独奏：独奏前的组合还记着，并且只开着一轨 */
const soloing = computed(() => !!beforeSolo.value && onIds().length === 1)

const presetOptions = computed(() => (Object.keys(PRESETS) as Preset[])
  .filter(k => {
    if (k === 'solo') return !!props.analysis?.solo_source
    if (k === 'source') return st.tracks.some(t => t.id === 'source')
    if (k === 'midi') return true
    if (k === 'compare' && props.analysis?.midi_input && !props.analysis.solo_source) return false
    return st.tracks.some(t => t.id !== 'source' && t.id !== 'click' && !isMidi(t.id))
  })
  .map(k => ({ value: k, label: PRESETS[k].label })))
const preset = computed<Preset | null>({
  get: () => {
    return engine.currentPreset()
  },
  set: p => {
    if (!p) return
    beforeSolo.value = null
    engine.applyPreset(p)
  },
})

// 音量浮层
const mixOpen = ref(false)

/** 最近一次用指针点到的控件所在的组：键盘 Tab 过去的才把方向键让给它 */
let pointed: Element | null = null
function onPointer(e: PointerEvent) {
  pointed = (e.target as Element).closest('[role="radiogroup"], [role="slider"], input')
}

function onKey(e: KeyboardEvent) {
  if (e.key === 'Tab') pointed = null
  const el = e.target as HTMLElement
  // 开着对话框、菜单、下拉时按键归它们；音量浮层例外，边听边调时空格、跳小节照常
  if (hasOpenLayer() && !mixOpen.value) return
  if (e.ctrlKey || e.metaKey || e.altKey) return
  // 文本框、下拉框里的按键归它们自己
  if (el.closest('input:not([type="range"]), select, textarea, [role="combobox"], [contenteditable]')) return
  if (e.code === 'BracketLeft' || e.code === 'BracketRight') {
    e.preventDefault()
    stepRate(e.code === 'BracketLeft' ? -1 : 1)
  } else if (e.code === 'KeyM' && canSwitch.value) {
    // 原声 ⇄ MIDI；两种都有时先换成 MIDI
    e.preventDefault()
    switchSide(engine.side() === 'midi' ? 'audio' : 'midi')
  } else if (e.code === 'Space') {
    // 焦点停在刚点过的按钮上时，空格也是播放 / 暂停，不是再按一次那个按钮
    e.preventDefault()
    engine.toggle()
  } else if (e.code === 'ArrowLeft' || e.code === 'ArrowRight') {
    // 正在编辑的卷帘：方向键是换选中的音
    if (el.closest('[data-own-arrows]')) return
    // 用键盘走到分段选择、滑块上时，方向键归它们；鼠标点过之后焦点虽然还在那儿，方向键仍是跳小节
    const widget = el.closest('[role="radio"], [role="slider"], input')
    if (widget && !pointed?.contains(widget)) return
    const a = props.analysis
    if (!a) return
    e.preventDefault()
    e.stopPropagation()
    // 读引擎而不是每帧刷新的 now：连按时 now 还没跟上
    const i = barAt(a.bars, engine.time())
    const j = Math.max(0, Math.min(a.bars.length - 1, i + (e.code === 'ArrowLeft' ? -1 : 1)))
    engine.seek(a.bars[j].time)
  }
}
// 捕获阶段：先于分段选择自己的方向键处理
onMounted(() => {
  window.addEventListener('keydown', onKey, true)
  window.addEventListener('pointerdown', onPointer, true)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey, true)
  window.removeEventListener('pointerdown', onPointer, true)
})
</script>

<template>
  <footer class="deck">
    <RButton
      :icon="st.playing ? 'i-jannchie-fill-pause' : 'i-jannchie-fill-play'"
      :label="`${st.playing ? '暂停' : '播放'}（空格）`"
      variant="primary"
      size="lg"
      round
      :loading="st.loading"
      :disabled="!analysis"
      aria-keyshortcuts="Space"
      @click="engine.toggle()"
    />

    <div class="deck__readout">
      <span class="deck__time num">{{ fmtTime(shown) }}<span class="text-text-3"> / {{ fmtTime(st.duration) }}</span></span>
      <span class="deck__where">
        <span class="text-text-3">小节</span> <span class="num">{{ barLabel }}</span>
        <span v-if="chordLabel" class="deck__chord">{{ chordLabel }}</span>
      </span>
    </div>

    <div
      class="deck__seek"
      role="slider"
      tabindex="0"
      aria-label="播放位置"
      :aria-valuemin="0"
      :aria-valuemax="Math.round(st.duration)"
      :aria-valuenow="Math.round(shown)"
      :aria-valuetext="fmtTime(shown)"
      :class="{ 'is-scrubbing': scrubbing !== null }"
      @pointerdown="scrub"
      @keydown="seekKey"
    >
      <div class="deck__groove">
        <span v-for="(x, i) in ticks" :key="i" class="deck__tick" :style="{ left: `${x}%` }" />
        <span class="deck__fill" :style="{ width: `${progress * 100}%` }" />
        <span class="deck__knob" :style="{ left: `${progress * 100}%` }" />
      </div>
    </div>

    <div class="deck__right">
      <RSelect
        v-model="rate"
        v-tooltip="'播放速度，不变调（[ 慢一档，] 快一档）'"
        :options="RATE_OPTIONS"
        label="播放速度"
        :set="st.rate !== 1"
        size="sm"
        align="end"
        aria-keyshortcuts="[ ]"
      />
      <RSegmented v-model="preset" :options="presetOptions" label="听什么" size="sm" :disabled="!analysis" />
    </div>

    <div class="deck__mixer">
      <RSegmented
        v-if="canSwitch"
        v-model="side"
        v-tooltip="'正在听的声部换成原声或 MIDI（M）'"
        :options="sideOptions"
        label="原声或 MIDI"
        size="sm"
        aria-keyshortcuts="M"
      />
      <div v-for="g in groups" :key="g.id" class="deck__group" role="group" :aria-label="g.label || '节拍器'">
        <span v-if="g.label" class="deck__group-label">{{ g.label }}</span>
        <button
          v-for="t in g.tracks"
          :key="t.id"
          v-tooltip="t.id === 'click' ? '节拍器' : `${t.label}${isMidi(t.id) ? ' MIDI' : ''}：单击独奏，Ctrl / Shift + 单击多选`"
          type="button"
          class="chip"
          :class="{ 'is-pending': !t.loaded }"
          :aria-pressed="t.on"
          @click="pick(t, $event)"
        >
          <span v-if="t.id === 'click'" class="i-jannchie-metronome" aria-label="节拍器" />
          <template v-else>
            <span class="deck__dot" :style="{ background: `var(--part-${partOf(t.id)}, var(--chart-other))` }" />{{ t.label }}
          </template>
        </button>
      </div>

      <RButton v-if="soloing" icon="i-jannchie-undo" size="sm" variant="ghost" @click="unsolo">取消独奏</RButton>

      <RPopover v-model:open="mixOpen" align="end">
        <template #trigger="{ toggle, attrs }">
          <RButton icon="i-jannchie-volume" label="音量" size="sm" :disabled="!st.tracks.length" v-bind="attrs" @click="toggle" />
        </template>
        <div class="max-h-[60vh] w-76 overflow-y-auto px-3 py-2">
          <template v-for="g in groups" :key="g.id">
            <p v-if="g.label" class="group-label px-0">{{ g.label }}</p>
            <hr v-else class="divider my-2" />
            <label v-for="t in g.tracks" :key="t.id" class="mix" :class="{ 'is-off': !t.on }">
              <span>{{ t.label }}</span>
              <input
                v-model.number="t.volume"
                class="slider"
                type="range"
                min="0"
                max="1.5"
                step="0.01"
                :style="{ '--value': `${(t.volume / 1.5) * 100}%` }"
                :aria-label="`${t.label}${isMidi(t.id) ? ' MIDI' : ''}音量`"
                @input="engine.applyMix()"
              />
              <span class="mix__value num">{{ Math.round(t.volume * 100) }}</span>
            </label>
          </template>
        </div>
      </RPopover>
    </div>
  </footer>
</template>

<style scoped>
.deck {
  display: grid;
  grid-template-columns: auto minmax(7.5rem, auto) minmax(10rem, 1fr) auto;
  align-items: center;
  gap: 1.25rem;
  min-height: 4.5rem;
  padding: 0 1rem;
}

.deck__readout {
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
  min-width: 0;
}

.deck__time {
  font-size: 0.9375rem;
  font-weight: 500;
}

.deck__time span {
  font-size: 0.75rem;
  font-weight: 400;
}

.deck__where {
  display: flex;
  align-items: baseline;
  gap: 0.25rem;
  font-size: 0.75rem;
  white-space: nowrap;
}

.deck__chord {
  margin-left: 0.5rem;
  font-weight: 500;
  color: var(--text);
}

/* 进度条：可点的高度比看到的大 */
.deck__seek {
  display: flex;
  align-items: center;
  height: 1.75rem;
  cursor: pointer;
  touch-action: none;
  border-radius: var(--radius-sm);
}

.deck__groove {
  position: relative;
  width: 100%;
  height: 4px;
  border-radius: var(--radius-full);
  background: var(--groove);
}

.deck__tick {
  position: absolute;
  top: -2px;
  width: 1px;
  height: 8px;
  background: var(--line-3);
}

.deck__fill {
  position: absolute;
  inset: 0 auto 0 0;
  border-radius: inherit;
  background: var(--text-2);
}

.deck__seek:hover .deck__fill,
.deck__seek.is-scrubbing .deck__fill {
  background: var(--text);
}

.deck__knob {
  position: absolute;
  top: 50%;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--text);
  transform: translate(-50%, -50%) scale(0);
  transition: transform var(--duration-fast) var(--ease);
}

.deck__seek:hover .deck__knob,
.deck__seek:focus-visible .deck__knob,
.deck__seek.is-scrubbing .deck__knob {
  transform: translate(-50%, -50%) scale(1);
}

.deck__right {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.deck__mixer {
  grid-column: 1 / -1;
  flex-wrap: wrap;
  display: flex;
  align-items: center;
  gap: 0.75rem;
  min-width: 0;
}

.deck__group {
  flex-wrap: wrap;
  display: flex;
  align-items: center;
  gap: 0.25rem;
}

.deck__group-label {
  margin-right: 0.125rem;
  white-space: nowrap;
  font-size: 0.6875rem;
  color: var(--text-3);
}

.is-pending {
  opacity: 0.45;
}

.chip:not([aria-pressed='true']) .deck__dot {
  opacity: 0.5;
}

.deck__dot {
  opacity: 0.35;
}

.deck__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.mix {
  display: grid;
  grid-template-columns: 7rem 1fr 2rem;
  align-items: center;
  gap: 0.625rem;
  min-height: 1.75rem;
  font-size: 0.8125rem;
}

.mix.is-off {
  color: var(--text-3);
}

.mix__value {
  font-size: 0.75rem;
  text-align: right;
  color: var(--text-3);
}

@media (max-width: 1280px) {
  .deck {
    padding: 0.5rem 1rem;
    row-gap: 0.25rem;
  }

  .deck__mixer {
    padding-bottom: 0.25rem;
  }
}

@media (max-width: 720px) {
  .deck {
    grid-template-columns: auto 1fr;
  }

  .deck__seek,
  .deck__right {
    grid-column: 1 / -1;
  }

  /* 音轨排成一行横着滑，折行会占掉半个屏幕 */
  .deck__right,
  .deck__mixer {
    overflow-x: auto;
    scrollbar-width: none;
  }

  .deck__mixer,
  .deck__group {
    flex-wrap: nowrap;
  }

  .deck__right > *,
  .deck__mixer > * {
    flex-shrink: 0;
  }
}
</style>
