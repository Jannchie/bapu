<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref, shallowRef, watch } from 'vue'
import Segmented from 'harl-ui/Segmented.vue'
import { api, prettyKey, type Analysis, type Download, type Job, type JobOptions, type NoteData, type Part } from './api'
import ChordChart from './components/ChordChart.vue'
import DownloadMenu from './components/DownloadMenu.vue'
import FixBar from './components/FixBar.vue'
import Library from './components/Library.vue'
import PianoRoll from './components/PianoRoll.vue'
import Transport from './components/Transport.vue'
import { engine } from './engine'

// alphaTab 一百多 KB 加字体，只在打开乐谱时加载
const ScoreView = defineAsyncComponent(() => import('./components/ScoreView.vue'))

type View = 'score' | 'chords' | 'roll'
type ChordMode = 'symbol' | 'degree' | 'both'

const jobs = ref<Job[]>([])
const selected = ref<string | null>(location.hash.slice(1) || null)
const job = ref<Job | null>(null)
// 只整体替换、从不改内部：大对象（几千个音符、整段 alphaTex）不需要深层响应
const analysis = shallowRef<Analysis | null>(null)
// 声部（带原始音符）和下载列表：选中一首歌时和 analysis 一起取；重新编排后 notes_version 变了才重取声部
const parts = shallowRef<Part[]>([])
const downloads = shallowRef<Download[]>([])
const VIEWS = [
  { value: 'score', label: '乐谱' },
  { value: 'chords', label: '和弦谱' },
  { value: 'roll', label: '卷帘' },
] as const
const savedView = localStorage.getItem('bapu.view') as View
// 旧版的简谱 / 五线谱 / 六线谱视图都并进了乐谱
const view = ref<View>(VIEWS.some(v => v.value === savedView) ? savedView : 'score')
const chordMode = ref<ChordMode>('both')
const dragging = ref(false)
const uploading = ref(false)
const arranging = ref(false)
const error = ref('')
const DEFAULT_OPTS: Required<JobOptions> = { tempo_factor: 1, beats_per_bar: null, bar_shift: 0, key_override: null, detail: false }
const opts = ref<Required<JobOptions>>({ ...DEFAULT_OPTS })

watch(view, v => localStorage.setItem('bapu.view', v))

const CHORD_MODES = [
  { value: 'symbol', label: '和弦名' },
  { value: 'degree', label: '级数' },
  { value: 'both', label: '都显示' },
] as const

async function refreshJobs() {
  try {
    jobs.value = await api.jobs()
  } catch (e) {
    error.value = (e as Error).message
  }
}

let poll = 0
async function select(id: string | null) {
  engine.stop()
  selected.value = id
  location.hash = id ?? ''
  analysis.value = null
  parts.value = []
  downloads.value = []
  job.value = null
  error.value = ''
  clearTimeout(poll)
  if (!id) return
  await track(id)
}

async function track(id: string) {
  try {
    const j = await api.job(id)
    if (selected.value !== id) return
    job.value = j
    if (j.state === 'done') {
      opts.value = { ...DEFAULT_OPTS, ...(j.options ?? {}) }
      const [a, ps, files] = await Promise.all([api.analysis(id), api.parts(id), api.files(id)])
      if (selected.value !== id) return
      parts.value = ps
      downloads.value = files.downloads
      analysis.value = a
      refreshJobs()
      engine.load(id, a, ps, files.audio)
    } else if (j.state !== 'error') {
      poll = window.setTimeout(() => track(id), 800)
    }
  } catch (e) {
    error.value = (e as Error).message
  }
}

async function upload(files: FileList | null | undefined) {
  const file = files?.[0]
  if (!file) return
  uploading.value = true
  try {
    const { id } = await api.upload(file)
    await refreshJobs()
    await select(id)
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    uploading.value = false
  }
}

async function remove(id: string) {
  await api.remove(id)
  if (selected.value === id) select(null)
  refreshJobs()
}

/** 等后端编排：期间 FixBar 显示忙；出错弹提示 */
async function arrangeWith(task: () => Promise<void>) {
  arranging.value = true
  try {
    await task()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    arranging.value = false
  }
}

/** 换上新的编排结果（和换了的声部），播放引擎跟着换。id 不是眼前这首了（等结果时换了歌）就不换 */
function apply(id: string, a: Analysis, ps?: Part[]) {
  if (selected.value !== id) return
  if (ps) {
    parts.value = ps
    engine.setParts(ps)
  }
  analysis.value = a
  engine.setAnalysis(a)
}

/** 换掉一个声部 */
const withPart = (p: Part) => parts.value.map(x => (x.id === p.id ? p : x))

function rearrange(patch: Partial<JobOptions>) {
  const id = selected.value
  if (!id || !analysis.value) return
  opts.value = { ...opts.value, ...patch }
  return arrangeWith(async () => {
    const a = await api.arrange(id, opts.value)
    const ps = a.notes_version !== analysis.value?.notes_version ? await api.parts(id) : undefined
    apply(id, a, ps)
  })
}

// 卷帘里改了声部的音符：界面先换上，停手一会儿再存到后端（存完重新编排，谱面跟着变）。
// 一次只发一个请求，存的时候又改了就存最新的那份
let pendingEdit: { id: string; part: string; notes: NoteData[] } | null = null
let editTimer = 0
let saving = false

function editPart(part: string, notes: NoteData[]) {
  const id = selected.value
  if (!id) return
  parts.value = parts.value.map(p => (p.id === part ? { ...p, notes, edited: true } : p))
  engine.setParts(parts.value)
  pendingEdit = { id, part, notes }
  clearTimeout(editTimer)
  editTimer = window.setTimeout(saveEdit, 250)
}

async function saveEdit() {
  if (saving || !pendingEdit) return
  const e = pendingEdit
  pendingEdit = null
  saving = true
  await arrangeWith(async () => {
    const r = await api.editPart(e.id, e.part, e.notes)
    if (pendingEdit) return // 又改了，等下一份的结果
    // 音符留着界面上的那份（卷帘靠它认出是自己改的），只更新「改过」：改回模型结果时后端已经丢掉修改
    const ps = parts.value.map(p => (p.id === e.part ? { ...p, edited: r.part.edited } : p))
    apply(e.id, r.analysis, ps)
  })
  saving = false
  if (pendingEdit) saveEdit()
}

function resetPart(part: string) {
  const id = selected.value
  if (!id) return
  clearTimeout(editTimer)
  pendingEdit = null
  return arrangeWith(async () => {
    const r = await api.resetPart(id, part)
    apply(id, r.analysis, withPart(r.part))
  })
}

const facts = computed(() => {
  const a = analysis.value
  if (!a) return null
  const modeName = a.key.mode === 'major' ? '大调' : '小调'
  const keyRoot = prettyKey(a.key.name.replace(/m$/, ''))
  return {
    key: `${keyRoot} ${modeName}`,
    tempo: Math.round(a.tempo),
    meter: `${a.grid.beats_per_bar}/4`,
    bars: a.bars.filter(b => !b.pickup).length,
    cents: Math.round(a.tuning * 100),
    unsure: a.key.confidence < 0.5,
  }
})

function onDrop(e: DragEvent) {
  dragging.value = false
  upload(e.dataTransfer?.files)
}

onMounted(async () => {
  await refreshJobs()
  if (selected.value) track(selected.value)
})

watch(jobs, list => {
  // 列表里还有在跑的任务就持续刷新进度
  if (list.some(j => j.state === 'running' || j.state === 'queued')) setTimeout(refreshJobs, 1500)
})

const inputEl = ref<HTMLInputElement>()
const pick = () => inputEl.value?.click()
</script>

<template>
  <div
    class="shell bg-rail text-ink"
    @dragover.prevent="dragging = true"
    @dragleave.self="dragging = false"
    @drop.prevent="onDrop"
  >
    <Library
      class="shell__side"
      :jobs="jobs"
      :selected="selected"
      :uploading="uploading"
      @select="select"
      @remove="remove"
      @upload="pick"
    />
    <input ref="inputEl" type="file" accept="audio/*" hidden @change="upload(($event.target as HTMLInputElement).files)" />

    <main class="shell__main">
      <div v-if="!selected" class="empty-state h-full">
        <span class="empty-icon"><span class="i-jannchie-file-music" aria-hidden="true" /></span>
        <p class="empty-title">拖入一首歌</p>
        <p class="empty-text">mp3 / wav / flac</p>
        <button type="button" class="btn btn--primary" :disabled="uploading" @click="pick">
          <span class="i-jannchie-upload" aria-hidden="true" />添加音频
        </button>
      </div>

      <div v-else-if="job && job.state !== 'done'" class="empty-state h-full">
        <template v-if="job.state === 'error'">
          <span class="empty-icon empty-icon--danger"><span class="i-jannchie-alert-triangle" aria-hidden="true" /></span>
          <p class="empty-title">{{ job.title }}</p>
          <p class="empty-text">处理失败：{{ job.stage }}</p>
        </template>
        <template v-else>
          <p class="empty-title">{{ job.title }}</p>
          <p class="empty-text">{{ job.stage }}</p>
          <div class="meter mt-4">
            <span :style="{ width: `${job.progress * 100}%` }" />
          </div>
          <p class="empty-text num">{{ Math.round(job.progress * 100) }}%</p>
        </template>
      </div>

      <div v-else-if="analysis && facts" class="page">
        <div class="page-top">
          <header class="page-header">
            <div class="page-header__title">
              <h1 class="page-title">{{ analysis.title }}</h1>
            </div>
            <dl class="facts">
              <div>
                <dt>调性</dt>
                <dd>{{ facts.key }}<span v-if="facts.unsure" class="ink-soft" title="大小调区分不确定">?</span></dd>
              </div>
              <div><dt>速度</dt><dd class="num">♩ {{ facts.tempo }}</dd></div>
              <div><dt>拍号</dt><dd class="num">{{ facts.meter }}</dd></div>
              <div><dt>小节</dt><dd class="num">{{ facts.bars }}</dd></div>
              <div><dt>音准</dt><dd class="num">{{ facts.cents >= 0 ? '+' : '' }}{{ facts.cents }}¢</dd></div>
            </dl>
          </header>
          <div class="page-toolbar">
            <Segmented v-model="view" :options="VIEWS" label="视图" />
            <Segmented
              v-if="view === 'chords'"
              v-model="chordMode"
              :options="CHORD_MODES"
              label="和弦显示"
              small
            />
            <div class="ml-auto flex items-center gap-2">
              <FixBar :opts="opts" :busy="arranging" :detail-available="analysis.detail_available !== false" @change="rearrange" />
              <DownloadMenu :job-id="selected" :downloads="downloads" />
            </div>
          </div>
        </div>

        <div class="page-body">
          <ScoreView v-if="view === 'score'" :analysis="analysis" />
          <ChordChart v-else-if="view === 'chords'" :analysis="analysis" :chord-mode="chordMode" />
          <PianoRoll v-else :analysis="analysis" :parts="parts" @edit="editPart" @reset="resetPart" />
        </div>
      </div>

      <Transition name="fade">
        <button v-if="error" type="button" class="toast popover" @click="error = ''">
          <span class="i-jannchie-alert-circle text-danger" aria-hidden="true" />{{ error }}
        </button>
      </Transition>
    </main>

    <Transport class="shell__deck" :analysis="analysis" />

    <div v-if="dragging" class="veil"><span>松手开始扒谱</span></div>
  </div>
</template>

<style scoped>
/* 底色是侧栏和播放条的；页面是嵌在里面浅一档的面板 */
.shell {
  display: grid;
  grid-template:
    'side main' minmax(0, 1fr)
    'deck deck' auto / var(--sidebar-w) minmax(0, 1fr);
  height: 100dvh;
  overflow: hidden;
}

.shell__side {
  grid-area: side;
}

.shell__main {
  grid-area: main;
  position: relative;
  min-width: 0;
  overflow-y: auto;
  margin: 0.5rem 0.5rem 0 0;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  background: var(--surface);
}

.shell__deck {
  grid-area: deck;
}

.facts {
  display: flex;
  gap: 1.5rem;
  margin: 0;
}

.facts div {
  display: flex;
  align-items: baseline;
  gap: 0.375rem;
}

.facts dt {
  font-size: 0.75rem;
  color: var(--text-3);
}

.facts dd {
  margin: 0;
  font-size: 0.875rem;
  font-weight: 500;
}

.page-body {
  padding-top: 0.5rem;
}

.meter {
  width: min(20rem, 70vw);
  height: 4px;
  overflow: hidden;
  border-radius: var(--radius-full);
  background: var(--groove);
}

.meter span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--text);
  transition: width 0.4s var(--ease);
}

.toast {
  position: sticky;
  bottom: 1rem;
  left: 100%;
  z-index: 20;
  display: flex;
  align-items: center;
  gap: 0.5rem;
  max-width: 28rem;
  margin: 0 1rem 0 auto;
  padding: 0.625rem 0.875rem;
  color: var(--text);
  font-size: 0.8125rem;
  text-align: left;
  cursor: pointer;
}

.veil {
  position: fixed;
  inset: 0;
  z-index: 50;
  display: grid;
  place-items: center;
  background: var(--scrim);
  pointer-events: none;
}

.veil span {
  padding: 1rem 1.5rem;
  border-radius: var(--radius-lg);
  background: var(--pop);
  font-size: 1.125rem;
  font-weight: 500;
}

@media (max-width: 860px) {
  .shell {
    grid-template:
      'side' auto
      'main' minmax(0, 1fr)
      'deck' auto / minmax(0, 1fr);
  }

  .shell__side {
    max-height: 30vh;
  }

  .shell__main {
    margin: 0 0.5rem;
  }

  /* 窄屏上页头折成好几行，粘在顶上会占掉大半个面板，谱面只剩一条缝 */
  .page-top {
    position: static;
  }

  .facts {
    flex-wrap: wrap;
    gap: 0.25rem 1rem;
  }
}
</style>
