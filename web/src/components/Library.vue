<script setup lang="ts">
import { cycleScheme, schemeMode } from 'harl-ui/scheme'
import { computed } from 'vue'
import type { Job } from '../api'

defineProps<{ jobs: Job[]; selected: string | null; uploading: boolean }>()
const emit = defineEmits<{ select: [id: string]; remove: [id: string]; upload: [] }>()

const schemeIcon = computed(() =>
  schemeMode.value === 'system' ? 'i-jannchie-monitor' : schemeMode.value === 'light' ? 'i-jannchie-sun' : 'i-jannchie-moon',
)
const schemeLabel = computed(() =>
  schemeMode.value === 'system' ? '配色：跟随系统' : schemeMode.value === 'light' ? '配色：浅色' : '配色：深色',
)
</script>

<template>
  <aside class="side">
    <div class="side__brand">
      <span class="side__mark">扒谱</span>
      <span class="ink-soft text-xs">bapu</span>
      <button type="button" class="icon-btn icon-btn--sm ml-auto" :aria-label="schemeLabel" :title="schemeLabel" @click="cycleScheme">
        <span :class="schemeIcon" aria-hidden="true" />
      </button>
    </div>

    <button type="button" class="btn btn--wide side__upload" :disabled="uploading" @click="emit('upload')">
      <span class="i-jannchie-upload" aria-hidden="true" />{{ uploading ? '上传中…' : '添加音频' }}
    </button>

    <p class="group-label side__label">曲库</p>
    <nav class="side__list" aria-label="曲库">
      <div
        v-for="j in jobs"
        :key="j.id"
        class="side__row"
        :class="{ 'is-selected': j.id === selected }"
        role="button"
        tabindex="0"
        :aria-current="j.id === selected ? 'page' : undefined"
        @click="emit('select', j.id)"
        @keydown.enter="emit('select', j.id)"
      >
        <span class="side__title">{{ j.title }}</span>
        <span v-if="j.state === 'running' || j.state === 'queued'" class="side__meta num">{{ Math.round(j.progress * 100) }}%</span>
        <span v-else-if="j.state === 'error'" class="side__meta text-danger">失败</span>
        <button
          type="button"
          class="icon-btn icon-btn--sm side__del"
          :aria-label="`删除 ${j.title}`"
          @click.stop="emit('remove', j.id)"
        >
          <span class="i-jannchie-trash" aria-hidden="true" />
        </button>
      </div>
    </nav>
  </aside>
</template>

<style scoped>
.side {
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 0.5rem 0.5rem 0.75rem;
}

.side__brand {
  display: flex;
  align-items: baseline;
  gap: 0.5rem;
  padding: 0.5rem 0.25rem 0.75rem 0.5rem;
}

.side__brand .icon-btn {
  align-self: center;
}

.side__mark {
  font-size: 1.0625rem;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.side__upload {
  justify-content: flex-start;
}

.side__label {
  padding: 1rem 0.5rem 0.375rem;
}

.side__list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.side__row {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  min-height: 2rem;
  padding: 0 0.25rem 0 0.5rem;
  border-radius: var(--radius-md);
  color: var(--text-2);
  cursor: pointer;
  transition: background-color var(--duration-fast) var(--ease);
}

.side__row:hover {
  background: var(--fill);
  color: var(--text);
}

.side__row.is-selected {
  background: var(--fill-hover);
  color: var(--text);
  font-weight: 500;
}

.side__title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.side__meta {
  flex-shrink: 0;
  font-size: 0.75rem;
  color: var(--text-3);
}

.side__del {
  opacity: 0;
}

.side__row:hover .side__del,
.side__row:focus-within .side__del {
  opacity: 1;
}

@media (hover: none) {
  .side__del {
    opacity: 1;
  }
}
</style>
