<script setup lang="ts">
import { type MenuItem, RButton, useMenu, useToast } from '@roku-ui/vue'
import { computed, onMounted, ref, watch } from 'vue'
import type { Command, Desktop, Update } from '../desktop'
import { cycleScheme, scheme, schemeMode } from '../scheme'

// 桌面应用的标题栏：和侧栏、播放栏同一个底色，右边留给系统的窗口按钮。高度和 desktop/src/main.ts 的 TITLE_BAR 一样
const props = defineProps<{ desktop: Desktop }>()

const menu = useMenu()
const toast = useToast()
const version = ref('')
const update = ref<Update>({ state: 'off' })
const full = ref(false)
/** 从菜单里点的检查更新，要说结果；自己在后台查的不出声 */
let asked = false

const run = (command: Command) => props.desktop.run(command)

function checkUpdate() {
  asked = true
  run('check-update')
}

function onUpdate(next: Update) {
  update.value = next
  if (!asked || next.state === 'checking') return
  asked = false
  if (next.state === 'downloading') toast.show({ message: `正在下载 ${next.version}`, icon: 'i-jannchie-download', key: 'update' })
  if (next.state === 'latest') toast.show({ message: '已经是最新版本', icon: 'i-jannchie-check', key: 'update' })
  if (next.state === 'error') toast.show({ message: `检查更新失败：${next.message}`, icon: 'i-jannchie-alert-circle', tone: 'danger', key: 'update', duration: 8000 })
}

const updateItem = computed<MenuItem>(() => {
  const u = update.value
  const item = { id: 'update', icon: 'i-jannchie-refresh' }
  if (u.state === 'ready') return { ...item, label: `重启并更新到 ${u.version}`, onSelect: () => run('install-update') }
  if (u.state === 'downloading') return { ...item, label: `正在下载 ${u.version}（${Math.round(u.percent)}%）`, disabled: true }
  if (u.state === 'checking') return { ...item, label: '正在检查更新…', disabled: true }
  return { ...item, label: '检查更新', disabled: u.state === 'off', onSelect: checkUpdate }
})

function openMenu(e: MouseEvent) {
  menu.openFromAnchor(e.currentTarget as HTMLElement, [
    { id: 'open', label: '打开乐谱…', icon: 'i-jannchie-file-music', shortcut: 'Ctrl+O', onSelect: () => run('open') },
    { id: 'd1', divider: true },
    { id: 'pick', label: '选择曲库文件夹…', icon: 'i-jannchie-library', onSelect: () => run('pick-library') },
    { id: 'show', label: '打开曲库文件夹', icon: 'i-jannchie-folder-open', onSelect: () => run('show-library') },
    { id: 'd2', divider: true },
    { id: 'in', label: '放大', icon: 'i-jannchie-plus', shortcut: 'Ctrl++', onSelect: () => run('zoom-in') },
    { id: 'out', label: '缩小', icon: 'i-jannchie-minus', shortcut: 'Ctrl+-', onSelect: () => run('zoom-out') },
    { id: 'reset', label: '原始大小', icon: 'i-jannchie-rotate-ccw', shortcut: 'Ctrl+0', onSelect: () => run('zoom-reset') },
    { id: 'full', label: '全屏', icon: 'i-jannchie-fullscreen', shortcut: 'F11', onSelect: () => run('fullscreen') },
    { id: 'd3', divider: true },
    { id: 'version', heading: `版本 ${version.value}` },
    updateItem.value,
    { id: 'quit', label: '退出', icon: 'i-jannchie-power', shortcut: 'Ctrl+Q', onSelect: () => run('quit') },
  ])
}

const schemeIcon = computed(() =>
  schemeMode.value === 'system' ? 'i-jannchie-monitor' : schemeMode.value === 'light' ? 'i-jannchie-sun' : 'i-jannchie-moon',
)
const schemeLabel = computed(() =>
  schemeMode.value === 'system' ? '配色：跟随系统' : schemeMode.value === 'light' ? '配色：浅色' : '配色：深色',
)

/** token 是 oklch 的，窗口按钮只认 #rrggbb：画一个点读回来 */
function hex(color: string) {
  const g = new OffscreenCanvas(1, 1).getContext('2d')!
  g.fillStyle = color
  g.fillRect(0, 0, 1, 1)
  return `#${[...g.getImageData(0, 0, 1, 1).data.slice(0, 3)].map(v => v.toString(16).padStart(2, '0')).join('')}`
}

onMounted(async () => {
  watch(scheme, () => {
    const style = getComputedStyle(document.documentElement)
    props.desktop.paint({ symbol: hex(style.getPropertyValue('--text-2')), background: hex(style.getPropertyValue('--bg')) })
  }, { immediate: true, flush: 'post' })
  props.desktop.onUpdate(onUpdate)
  props.desktop.onFullscreen(on => { full.value = on })
  const info = await props.desktop.info()
  version.value = info.version
  update.value = info.update
})
</script>

<template>
  <!-- 菜单开着时不能拖窗口：拖动区收不到点击，菜单就关不掉 -->
  <header class="title-bar" :class="{ 'title-bar--still': menu.request.value, 'title-bar--full': full }">
    <button type="button" class="title-bar__app" aria-haspopup="menu" :aria-expanded="!!menu.request.value" @click="openMenu">
      <img src="/favicon.svg" alt="" width="18" height="18">
      曲谱
      <span class="i-jannchie-chevron-down" aria-hidden="true" />
    </button>
    <div class="title-bar__end">
      <RButton v-if="update.state === 'ready'" size="sm" icon="i-jannchie-refresh" @click="run('install-update')">重启并更新到 <span class="num">{{ update.version }}</span></RButton>
      <RButton :icon="schemeIcon" :label="schemeLabel" size="sm" @click="cycleScheme()" />
    </div>
  </header>
</template>

<style scoped>
.title-bar {
  position: fixed;
  inset: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 2.5rem;
  /* 右边是系统的窗口按钮 */
  padding: 0 calc(100vw - env(titlebar-area-x, 0px) - env(titlebar-area-width, 100vw) + 0.5rem) 0 0.5rem;
  user-select: none;
  background: var(--bg);
  -webkit-app-region: drag;
}

/* 全屏时没有窗口按钮，上面那两个 env 却不变 */
.title-bar--full {
  padding-right: 0.5rem;
}

.title-bar--still {
  -webkit-app-region: no-drag;
}

.title-bar :is(button, .title-bar__end) {
  -webkit-app-region: no-drag;
}

.title-bar__app {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  height: 1.75rem;
  padding: 0 0.5rem;
  font: inherit;
  font-size: 0.8125rem;
  font-weight: 500;
  color: var(--text);
  background: none;
  border: 0;
  border-radius: var(--radius-md);
}

.title-bar__app:is(:hover, [aria-expanded='true']) {
  background: var(--fill-hover);
}

.title-bar__app [class^='i-'] {
  font-size: 0.75rem;
  color: var(--text-3);
}

.title-bar__end {
  display: flex;
  gap: 0.25rem;
  align-items: center;
}
</style>
