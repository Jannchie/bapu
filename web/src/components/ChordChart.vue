<script setup lang="ts">
import { computed, watch, ref } from 'vue'
import type { Analysis } from '../api'
import { barAt, now } from '../clock'
import { engine } from '../engine'

const props = defineProps<{ analysis: Analysis; chordMode: 'symbol' | 'degree' | 'both' }>()

const host = ref<HTMLElement>()
const tpb = computed(() => props.analysis.ticks_per_beat)

const cells = computed(() => {
  const first = props.analysis.bars[0]?.pickup ? 0 : 1
  return props.analysis.bars.map(bar => ({
    index: bar.index,
    number: bar.pickup ? '弱起' : String(bar.index + first),
    beats: bar.beats,
    time: bar.time,
    irregular: !bar.pickup && bar.beats !== props.analysis.grid.beats_per_bar,
    chords: bar.chords.map(c => ({ ...c, beat: c.start / tpb.value })),
  }))
})

const current = computed(() => barAt(props.analysis.bars, now.value))
watch(current, i => {
  if (!engine.state.playing) return
  host.value?.querySelector(`[data-bar="${i}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
})
</script>

<template>
  <div ref="host" class="chart">
    <button
      v-for="c in cells"
      :key="c.index"
      :data-bar="c.index"
      type="button"
      class="cell"
      :class="{ current: c.index === current }"
      @click="engine.seek(c.time)"
    >
      <span class="num tabular-nums">{{ c.number }}<em v-if="c.irregular"> {{ c.beats }}/4</em></span>
      <span class="slots">
        <span v-if="!c.chords.length" class="repeat">%</span>
        <span
          v-for="(ch, i) in c.chords"
          :key="i"
          class="chord"
          :style="{ left: `${(ch.beat / c.beats) * 100}%` }"
        >
          <b v-if="chordMode !== 'degree'">{{ ch.symbol }}</b>
          <i v-if="chordMode !== 'symbol'">{{ ch.degree }}</i>
        </span>
      </span>
    </button>
  </div>
</template>

<style scoped>
.chart {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 2px;
}
@media (max-width: 720px) {
  .chart {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.cell {
  position: relative;
  height: 4.75rem;
  padding: 0;
  border: none;
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  text-align: left;
  cursor: pointer;
  transition: background-color var(--duration-fast) var(--ease);
}
/* 每行四小节，行首留一点空，读的时候按行走 */
.cell:nth-child(4n + 1) {
  border-top-left-radius: var(--radius-md);
  border-bottom-left-radius: var(--radius-md);
}
.cell:hover {
  background: var(--fill-hover);
}
.cell.current {
  background: var(--now-soft);
  box-shadow: inset 0 0 0 1px var(--now);
}
.cell.current .chord b {
  color: var(--now);
}
.num {
  position: absolute;
  left: 0.5rem;
  top: 0.375rem;
  font-size: 0.6875rem;
  color: var(--text-3);
}
.num em {
  font-style: normal;
  color: var(--warning);
}
.slots {
  position: absolute;
  inset: 1.625rem 0.625rem 0.5rem 0.625rem;
}
.chord {
  position: absolute;
  top: 0;
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
  white-space: nowrap;
}
.chord b {
  font-size: 1.0625rem;
  font-weight: 600;
  color: var(--text);
}
.chord i {
  font-style: normal;
  font-size: 0.75rem;
  color: var(--text-2);
}
.repeat {
  font-size: 1.125rem;
  color: var(--text-3);
}
</style>
