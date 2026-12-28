<script setup lang="ts">
import { RButton, RConfirmHost, RMenuHost, RResizeHandle, RToastHost, useConfirm, useSidebar, useToast } from '@roku-ui/vue'
import { defineAsyncComponent, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { api } from './api'
import { desktop } from './desktop'
import DropVeil from './components/DropVeil.vue'
import Library from './components/Library.vue'
import TitleBar from './components/TitleBar.vue'
import { type OpenScore, SCORE_SUFFIXES, type SongItem } from './song'

// alphaTab 有一兆多，先让曲库显示出来
const loadGpView = () => import('./components/GpView.vue')
const GpView = defineAsyncComponent(loadGpView)

const songs = ref<SongItem[]>([])
const hashId = () => location.hash.slice(1) || null
const selected = ref<string | null>(hashId())
const score = shallowRef<OpenScore | null>(null)
const failed = ref('')
const dragging = ref(false)
const adding = ref(false)
const sideWidth = ref(232)
const input = ref<HTMLInputElement>()

const sidebar = useSidebar()
const toast = useToast()
const { confirm } = useConfirm()
/** 出错：同时只留最新的一条 */
const fail = (e: unknown) =>
  toast.show({ message: (e as Error).message, icon: 'i-jannchie-alert-circle', tone: 'danger', key: 'error', duration: 8000 })

const refresh = async () => {
  try {
    const next = await api.songs()
    // 多半没变，不用重排整棵树
    if (JSON.stringify(next) !== JSON.stringify(songs.value)) songs.value = next
  } catch (e) {
    fail(e)
  }
}

async function open(id: string | null) {
  selected.value = id
  score.value = null
  failed.value = ''
  if (hashId() !== id) location.hash = id ?? ''
  if (!id) return
  try {
    // 组件和谱一起等，换上去时一步到位
    const [opened] = await Promise.all([api.open(id), loadGpView()])
    if (selected.value === id) score.value = opened
  } catch (e) {
    if (selected.value === id) failed.value = (e as Error).message
  }
}

async function add(files: Iterable<File>) {
  adding.value = true
  try {
    let last = ''
    for (const file of files) last = (await api.add(file)).id
    await refresh()
    if (last) open(last)
  } catch (e) {
    fail(e)
    refresh()
  } finally {
    adding.value = false
  }
}

async function remove({ id, title }: { id: string; title: string }) {
  if (!await confirm({ title: `移除「${title}」？`, message: '只从曲库移除，谱和录音文件还在。', confirmLabel: '移除', danger: true })) return
  try {
    await api.remove(id)
    if (selected.value === id) open(null)
  } catch (e) {
    fail(e)
  }
  refresh()
}

function onDrop(e: DragEvent) {
  dragging.value = false
  if (e.dataTransfer?.files.length) add([...e.dataTransfer.files])
}
function onPick() {
  const files = [...input.value?.files ?? []]
  if (input.value) input.value.value = ''
  if (files.length) add(files)
}
function onHash() {
  if (hashId() === selected.value) return
  open(hashId())
  refresh() // 可能是桌面应用刚加进来的
}

onMounted(() => {
  refresh()
  open(selected.value)
  window.addEventListener('hashchange', onHash)
  // 扒谱脚本随时会往曲库里放新的，切回来时看一眼
  window.addEventListener('focus', refresh)
})
onBeforeUnmount(() => {
  window.removeEventListener('hashchange', onHash)
  window.removeEventListener('focus', refresh)
})
</script>

<template>
  <TitleBar v-if="desktop" :desktop="desktop" />
  <div class="shell" :class="{ 'shell--desktop': desktop }" :style="{ '--sidebar-w': `${sideWidth}px` }" @dragover.prevent="dragging = true" @dragleave.self="dragging = false" @drop.prevent="onDrop">
    <Library name="曲谱" add-label="添加乐谱" :jobs="songs" :selected="selected" :uploading="adding" @select="open" @remove="remove" @upload="input?.click()" />
    <RResizeHandle v-model="sideWidth" label="曲库宽度" :min="200" :max="400" storage-key="bapu.sideWidth" />

    <GpView
      v-if="score" :id="score.id" :key="score.id" :name="score.name" :bytes="score.bytes" :warnings="score.warnings" :audio="score.audio"
      :load-audio="audio => api.audio(score!.id, audio)" @error="fail"
    />
    <template v-else>
      <main class="shell__panel">
        <div class="page">
          <header class="page-header md:hidden">
            <RButton class="shell__menu" icon="i-jannchie-menu" label="曲库" size="sm" @click="sidebar.show()" />
          </header>
          <div v-if="!selected" class="empty-state flex-1">
            <span class="empty-icon"><span class="i-jannchie-file-music" aria-hidden="true" /></span>
            <p class="empty-title">拖入一份谱</p>
            <p class="empty-text">gp / gp3 / gp4 / gp5 / gpx / alphatex</p>
            <RButton variant="primary" icon="i-jannchie-upload" :loading="adding" @click="input?.click()">添加乐谱</RButton>
          </div>
          <div v-else-if="failed" class="empty-state flex-1">
            <span class="empty-icon empty-icon--danger"><span class="i-jannchie-alert-triangle" aria-hidden="true" /></span>
            <p class="empty-title">打不开这首</p>
            <p class="empty-text">{{ failed }}</p>
          </div>
        </div>
      </main>
      <!-- 先占住播放栏的位置，谱打开时不跳 -->
      <footer class="shell__bottom min-h-18" />
    </template>
  </div>

  <input ref="input" type="file" :accept="SCORE_SUFFIXES.join()" multiple hidden @change="onPick">
  <DropVeil v-if="dragging" />

  <RToastHost />
  <RMenuHost />
  <RConfirmHost confirm-label="确定" cancel-label="取消" />
</template>

<style scoped>
/* 桌面应用的标题栏占住最上面一条，名字和配色按钮也在那里，侧栏就不用再放一遍（窄窗口的抽屉里还有） */
.shell--desktop {
  top: var(--title-bar-h);
}

@media (min-width: 768px) {
  .shell--desktop :deep(.shell__head) {
    display: none;
  }

  .shell--desktop :deep(.shell__panel) {
    margin-top: 0;
  }

  .shell--desktop :deep(.shell__scroll) {
    padding-top: 0;
  }
}
</style>
