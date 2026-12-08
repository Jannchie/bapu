<script setup lang="ts">
import Segmented from 'harl-ui/Segmented.vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Analysis } from '../api'
import { barAt, fmtTime, now } from '../clock'
import { engine, isMidi, partOf, PRESETS, type Preset, type TrackState } from '../engine'

const props = defineProps<{ analysis: Analysis | null }>()
const st = engine.state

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

function toggleTrack(t: TrackState) {
  t.on = !t.on
  engine.applyMix()
}

function solo(t: TrackState) {
  st.tracks.forEach(x => {
    if (x.id !== 'click') x.on = x.id === t.id
  })
  engine.applyMix()
}

const presetOptions = (Object.keys(PRESETS) as Preset[]).map(k => ({ value: k, label: PRESETS[k].label }))
const preset = computed<Preset | null>({
  get: () => {
    void st.tracks.map(t => t.on)
    return engine.currentPreset()
  },
  set: p => p && engine.applyPreset(p),
})

// 音量浮层
const mixOpen = ref(false)
const mixRoot = ref<HTMLElement>()
function outside(e: PointerEvent) {
  if (!mixRoot.value?.contains(e.target as Node)) mixOpen.value = false
}
watch(mixOpen, on => {
  if (on) document.addEventListener('pointerdown', outside, true)
  else document.removeEventListener('pointerdown', outside, true)
})

/** 最近一次用指针点到的控件所在的组：键盘 Tab 过去的才把方向键让给它 */
let pointed: Element | null = null
function onPointer(e: PointerEvent) {
  pointed = (e.target as Element).closest('[role="radiogroup"], [role="slider"], input')
}

function onKey(e: KeyboardEvent) {
  if (e.key === 'Tab') pointed = null
  const el = e.target as HTMLElement
  if (e.key === 'Escape' && mixOpen.value) {
    mixOpen.value = false
    return
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return
  // 文本框、下拉框里的按键归它们自己
  if (el.closest('input:not([type="range"]), select, textarea, [role="combobox"], [contenteditable]')) return
  if (e.code === 'Space') {
    // 焦点停在刚点过的按钮上时，空格也是播放 / 暂停，不是再按一次那个按钮
    e.preventDefault()
    engine.toggle()
  } else if (e.code === 'ArrowLeft' || e.code === 'ArrowRight') {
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
  document.removeEventListener('pointerdown', outside, true)
})
</script>

<template>
  <footer class="deck">
    <button
      type="button"
      class="icon-btn icon-btn--primary icon-btn--round icon-btn--lg deck__play"
      :disabled="!analysis || st.loading"
      :aria-label="st.playing ? '暂停' : '播放'"
      :title="`${st.playing ? '暂停' : '播放'}（空格）`"
      aria-keyshortcuts="Space"
      @click="engine.toggle()"
    >
      <span :class="st.playing ? 'i-jannchie-pause' : 'i-jannchie-play'" aria-hidden="true" />
    </button>

    <div class="deck__readout">
      <span class="deck__time num">{{ fmtTime(shown) }}<span class="ink-soft"> / {{ fmtTime(st.duration) }}</span></span>
      <span class="deck__where">
        <span class="ink-soft">小节</span> <span class="num">{{ barLabel }}</span>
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

    <Segmented v-model="preset" :options="presetOptions" label="听什么" small class="deck__presets" :disabled="!analysis" />

    <div class="deck__mixer">
      <span v-if="st.loading" class="i-jannchie-loading-spinner animate-spin ink-soft" aria-label="载入分轨" />
      <div v-for="g in groups" :key="g.id" class="deck__group" role="group" :aria-label="g.label || '节拍器'">
        <span v-if="g.label" class="deck__group-label">{{ g.label }}</span>
        <button
          v-for="t in g.tracks"
          :key="t.id"
          type="button"
          class="chip chip--sm deck__ch"
          :class="{ 'is-pending': !t.loaded }"
          :aria-pressed="t.on"
          :title="t.id === 'click' ? '节拍器' : `${t.label}${isMidi(t.id) ? ' MIDI' : ''}：单击开关，双击独奏`"
          @click="toggleTrack(t)"
          @dblclick="t.id !== 'click' && solo(t)"
        >
          <span v-if="t.id === 'click'" class="i-jannchie-metronome" aria-label="节拍器" />
          <template v-else>
            <span class="deck__dot" :style="{ background: `var(--part-${partOf(t.id)}, var(--chart-other))` }" />{{ t.label }}
          </template>
        </button>
      </div>

      <div ref="mixRoot" class="relative">
        <button
          type="button"
          class="icon-btn icon-btn--sm"
          aria-label="音量"
          title="音量"
          :aria-expanded="mixOpen"
          :disabled="!st.tracks.length"
          @click="mixOpen = !mixOpen"
        >
          <span class="i-jannchie-volume" aria-hidden="true" />
        </button>
        <Transition name="menu">
          <div v-if="mixOpen" class="popover deck__mixpop">
            <template v-for="g in groups" :key="g.id">
              <p v-if="g.label" class="group-label deck__mixhead">{{ g.label }}</p>
              <hr v-else class="divider deck__mixsep" />
              <label v-for="t in g.tracks" :key="t.id" class="deck__mixrow" :class="{ 'is-off': !t.on }">
                <span class="deck__mixname">{{ t.label }}</span>
                <input
                  v-model.number="t.volume"
                  class="range"
                  type="range"
                  min="0"
                  max="1.5"
                  step="0.01"
                  :style="{ '--pct': `${(t.volume / 1.5) * 100}%` }"
                  :aria-label="`${t.label}${isMidi(t.id) ? ' MIDI' : ''}音量`"
                  @input="engine.applyMix()"
                />
                <span class="deck__mixval num">{{ Math.round(t.volume * 100) }}</span>
              </label>
            </template>
          </div>
        </Transition>
      </div>
    </div>
  </footer>
</template>

<style scoped>
.deck {
  display: grid;
  grid-template-columns: auto minmax(7.5rem, auto) minmax(10rem, 1fr) auto auto;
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

.deck__time .ink-soft {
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
  font-weight: 600;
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

.deck__mixer {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  min-width: 0;
}

.deck__group {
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

.deck__ch {
  gap: 0.3125rem;
}

.deck__ch:not([aria-pressed='true']) {
  background: transparent;
  color: var(--text-3);
}

.deck__ch:not([aria-pressed='true']):hover {
  background: var(--fill);
  color: var(--text-2);
}

.deck__ch.is-pending {
  opacity: 0.45;
}

.deck__ch:not([aria-pressed='true']) .deck__dot {
  opacity: 0.35;
}

.deck__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.deck__mixpop {
  position: absolute;
  right: 0;
  bottom: calc(100% + 0.5rem);
  z-index: 40;
  display: grid;
  gap: 0.125rem;
  width: 17rem;
  padding: 0.5rem 0.75rem 0.625rem;
}

.deck__mixhead {
  padding: 0.375rem 0 0.125rem;
}

.deck__mixsep {
  margin: 0.375rem 0 0.25rem;
}

.deck__mixrow {
  display: grid;
  grid-template-columns: 3.5rem 1fr 2rem;
  align-items: center;
  gap: 0.625rem;
  min-height: 1.75rem;
  font-size: 0.8125rem;
}

.deck__mixrow.is-off {
  color: var(--text-3);
}

.deck__mixval {
  font-size: 0.75rem;
  text-align: right;
  color: var(--text-3);
}

@media (max-width: 1280px) {
  .deck {
    grid-template-columns: auto minmax(7.5rem, auto) minmax(10rem, 1fr) auto;
    padding: 0.5rem 1rem;
    row-gap: 0.25rem;
  }

  .deck__mixer {
    grid-column: 1 / -1;
    overflow-x: auto;
    padding-bottom: 0.25rem;
  }
}

@media (max-width: 720px) {
  .deck {
    grid-template-columns: auto 1fr;
  }

  .deck__seek,
  .deck__presets {
    grid-column: 1 / -1;
  }
}
</style>
