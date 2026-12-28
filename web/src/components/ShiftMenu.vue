<script setup lang="ts">
import type * as alphaTab from '@coderline/alphatab'
import { RPopover, RSegmented, RSelect } from '@roku-ui/vue'
import { computed, ref } from 'vue'
import { isShifted, type Octave, type Place, type Shift, type Shifts } from '../shift'

/** 移位：一轨升降八度、换个把位弹。两种谱面共用 */
const props = defineProps<{
  /** 看着的弦乐器轨，不止一轨时可以挑 */
  tracks: alphaTab.model.Track[]
  shifts: Shifts
  /** 听的是录音：八度变了声音不会变 */
  recorded: boolean
  disabled?: boolean
}>()
const emit = defineEmits<{ change: [track: alphaTab.model.Track, shift: Shift] }>()

const picked = ref(-1)
const track = computed(() => props.tracks.find(t => t.index === picked.value) ?? props.tracks[0])
const shift = computed(() => track.value && props.shifts.shiftOf(track.value))
const result = computed(() => track.value && props.shifts.resultOf(track.value))
const active = computed(() => !props.disabled && props.tracks.some(t => isShifted(props.shifts.shiftOf(t))))

const TRACKS = computed(() => props.tracks.map(t => ({ value: String(t.index), label: t.name || `音轨 ${t.index + 1}` })))
const OCTAVES = [
  { value: '-1', label: '降八度' },
  { value: '0', label: '原谱' },
  { value: '1', label: '升八度' },
]
const PLACES = computed(() => [
  // 移了八度，原来的弦品就用不上了，由程序挑
  { value: 'keep', label: shift.value?.octave ? '自动' : '原谱' },
  { value: 'low', label: '低' },
  { value: 'mid', label: '中' },
  { value: 'high', label: '高' },
])
const FRETS = Array.from({ length: 15 }, (_, i) => ({ value: String(i + 1), label: `第 ${i + 1} 把位` }))

function change(patch: Partial<Shift>) {
  if (track.value && shift.value) emit('change', track.value, { ...shift.value, ...patch })
}
const octave = computed<string | null>({
  get: () => String(shift.value?.octave ?? 0),
  set: v => change({ octave: Number(v) as Octave }),
})
const place = computed<string | null>({
  get: () => (typeof shift.value?.place === 'number' ? '' : shift.value?.place ?? 'keep'),
  set: v => v && change({ place: v as Place }),
})
const fret = computed<string | null>({
  get: () => (typeof shift.value?.place === 'number' ? String(shift.value.place) : null),
  set: v => v && change({ place: Number(v) }),
})
</script>

<template>
  <RPopover label="移位">
    <template #trigger="{ open, toggle, attrs }">
      <button type="button" class="chip" v-bind="attrs" :aria-pressed="open || active" :disabled="disabled || !track" @click="toggle">移位</button>
    </template>
    <div class="shift-menu">
      <template v-if="tracks.length > 1">
        <span>声部</span>
        <RSelect :model-value="String(track?.index)" :options="TRACKS" label="声部" size="sm" @update:model-value="v => (picked = Number(v))" />
      </template>
      <span>八度</span>
      <RSegmented v-model="octave" :options="OCTAVES" label="八度" size="sm" />
      <span>把位</span>
      <div class="flex flex-wrap items-center gap-2">
        <RSegmented v-model="place" :options="PLACES" label="把位" size="sm" />
        <RSelect v-model="fret" :options="FRETS" label="指定把位" placeholder="指定" size="sm" :set="!!fret" align="end" />
      </div>
      <ul v-if="result?.kept || result?.broken || (recorded && shift?.octave)" class="shift-menu__notes">
        <li v-if="result?.kept"><i /><span class="num">{{ result.kept }}</span> 个音超出指板，留在原来的八度</li>
        <li v-if="result?.broken"><i /><span class="num">{{ result.broken }}</span> 处击勾弦、滑音接不上，要重新拨弦</li>
        <li v-if="recorded && shift?.octave">录音还是原来的音高</li>
      </ul>
    </div>
  </RPopover>
</template>

<style scoped>
.shift-menu {
  display: grid;
  grid-template-columns: auto auto;
  gap: 0.5rem 0.75rem;
  align-items: center;
  justify-items: start;
  padding: 0.5rem 0.75rem;
  font-size: 0.8125rem;
}

.shift-menu__notes {
  grid-column: 1 / -1;
  padding: 0;
  margin: 0;
  color: var(--text-3);
  list-style: none;
}

/* 和谱上标出来的音一个颜色（shift.ts 的 MARK） */
.shift-menu__notes i {
  display: inline-block;
  width: 0.5rem;
  height: 0.5rem;
  margin-right: 0.375rem;
  background: #d98200;
  border-radius: 50%;
}
</style>
