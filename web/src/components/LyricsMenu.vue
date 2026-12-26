<script setup lang="ts">
import { RButton, RDialog } from '@roku-ui/vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api, type Lyrics } from '../api'

// 歌词：粘贴纯文本或 LRC，后端对齐到主唱后重新编排（旋律按字边界修正、挂上字），完成时 emit changed
const props = defineProps<{ jobId: string; hasLyrics: boolean }>()
const emit = defineEmits<{ changed: [] }>()

const open = ref(false)
const text = ref('')
const saved = ref<Lyrics | null>(null)
const error = ref('')
let poll = 0

async function load() {
  error.value = ''
  try {
    const l = await api.lyrics(props.jobId)
    saved.value = l
    text.value = l.text
    if (l.state === 'aligning') follow()
    else if (l.state === 'error') error.value = l.stage ?? '对齐失败'
  } catch (e) {
    error.value = (e as Error).message
  }
}

/** 对齐在后台跑：一直问到结束 */
function follow() {
  clearTimeout(poll)
  poll = window.setTimeout(async () => {
    const l = await api.lyrics(props.jobId).catch(() => null)
    if (!l) return
    saved.value = l
    if (l.state === 'aligning') return follow()
    if (l.state === 'error') error.value = l.stage ?? '对齐失败'
    else emit('changed')
  }, 1000)
}

async function save(value: string) {
  error.value = ''
  try {
    const l = await api.saveLyrics(props.jobId, value)
    saved.value = l
    text.value = l.text
    if (l.state === 'aligning') follow()
    else emit('changed')
  } catch (e) {
    error.value = (e as Error).message
  }
}

watch(open, on => {
  if (on) load()
})
onBeforeUnmount(() => clearTimeout(poll))

const aligning = computed(() => saved.value?.state === 'aligning')
</script>

<template>
  <RButton size="sm" icon="i-jannchie-edit" aria-haspopup="dialog" @click="open = true">
    歌词<span v-if="hasLyrics" class="dot dot--info" role="img" aria-label="已对齐" />
  </RButton>
  <RDialog v-model:open="open" title="歌词" close-label="关闭">
    <textarea
      v-model="text"
      class="input"
      rows="14"
      aria-label="歌词"
      placeholder="粘贴歌词：纯文本或 LRC"
      :disabled="aligning"
      spellcheck="false"
    />
    <template #footer>
      <span class="min-w-0 flex flex-1 items-center gap-1.5 text-[0.8125rem]" role="status">
        <template v-if="aligning">
          <span class="spinner" aria-hidden="true" />{{ saved?.stage }}
          <span class="num text-text-3">{{ Math.round((saved?.progress ?? 0) * 100) }}%</span>
        </template>
        <span v-else-if="error" class="text-danger">{{ error }}</span>
        <span v-else-if="saved?.state === 'done'" class="num text-text-3">已对齐 {{ saved.syllables.length }} 字</span>
      </span>
      <RButton v-if="saved?.text" variant="ghost" :disabled="aligning" @click="save('')">清除</RButton>
      <RButton
        variant="primary"
        :disabled="aligning || !text.trim() || (text === saved?.text && saved?.state === 'done')"
        @click="save(text)"
      >
        对齐
      </RButton>
    </template>
  </RDialog>
</template>
