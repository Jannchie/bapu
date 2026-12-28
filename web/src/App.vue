<script setup lang="ts">
import {
  RButton, RConfirmHost, RDialog, RMenuHost, RResizeHandle, RSegmented, RSelect, RToastHost,
  useConfirm, useMediaQuery, useSidebar, useToast, vTooltip,
} from '@roku-ui/vue'
import { computed, defineAsyncComponent, onMounted, ref, shallowRef, watch } from 'vue'
import { api, prettyKey, type Analysis, type Download, type Job, type JobOptions, type NoteData, type Part, type ScoreInfo } from './api'
import ChordChart from './components/ChordChart.vue'
import DownloadMenu from './components/DownloadMenu.vue'
import Inspector from './components/Inspector.vue'
import Library from 'bapu-player/components/Library.vue'
import LyricsMenu from './components/LyricsMenu.vue'
import PianoRoll from './components/PianoRoll.vue'
import Transport from './components/Transport.vue'
import { engine } from './engine'

// alphaTab 一百多 KB 加字体，只在打开乐谱时加载
const ScoreView = defineAsyncComponent(() => import('./components/ScoreView.vue'))
const loadGpView = () => import('bapu-player/components/GpView.vue')
const GpView = defineAsyncComponent(loadGpView)

type View = 'score' | 'chords' | 'roll'
type ChordMode = 'symbol' | 'degree' | 'both'

const jobs = ref<Job[]>([])
const selected = ref<string | null>(location.hash.slice(1) || null)
const job = ref<Job | null>(null)
// 只整体替换、从不改内部：大对象（几千个音符、整段 alphaTex）不需要深层响应
const analysis = shallowRef<Analysis | null>(null)
// 声部（带原始音符）和下载列表：选中一首歌时和 analysis 一起取；重新编排后 notes_version 变了才重取声部
const parts = shallowRef<Part[]>([])
const audioJob = ref('')
const recordings = computed(() => [
  { value: '', label: '不关联' },
  ...jobs.value.filter(j => j.kind === 'audio' && j.state === 'done').map(j => ({ value: j.id, label: j.title })),
])
const recording = computed<string | null>({ get: () => audioJob.value, set: v => linkRecording(v ?? '') })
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
/** 打开着的吉他谱（PDF 还原的，或 Guitar Pro 文件） */
const gp = shallowRef<{ id: string; name: string; bytes: Uint8Array; info: ScoreInfo } | null>(null)
/** 正在打开吉他谱（或还不知道是什么）：底栏先占住位置，不闪一下扒谱用的那条 */
const openingScore = computed(() => {
  if (!selected.value || gp.value) return false
  const kind = jobs.value.find(j => j.id === selected.value)?.kind ?? job.value?.kind
  return kind === undefined || kind === 'score'
})
const dragging = ref(false)
const uploading = ref(false)
const arranging = ref(false)
const DEFAULT_OPTS: Required<JobOptions> = { tempo_factor: 1, bpm: null, beats_per_bar: null, bar_shift: 0, key_override: null, detail: false,
  melody_source: '', melody_mode: 'smooth', octave: 0, max_fret: 22, fewer_shifts: true, fewer_skips: true, string_overrides: {} }
const opts = ref<Required<JobOptions>>({ ...DEFAULT_OPTS })

watch(view, v => localStorage.setItem('bapu.view', v))

/** 右侧的编排面板（编排修正、主旋律与吉他谱）和左侧曲库的开合，跨曲子记住 */
const inspector = ref(localStorage.getItem('bapu.inspector') === '1')
const sideCollapsed = ref(localStorage.getItem('bapu.sideCollapsed') === '1')
watch(inspector, v => localStorage.setItem('bapu.inspector', v ? '1' : '0'))
watch(sideCollapsed, v => localStorage.setItem('bapu.sideCollapsed', v ? '1' : '0'))
/** 编排改过默认值：面板关着时按钮上带个点 */
const tweaked = computed(() => {
  const o = opts.value
  return o.tempo_factor !== 1 || o.bpm != null || o.beats_per_bar !== null || o.bar_shift !== 0 || o.key_override !== null || o.detail || !!analysis.value?.solo_source
})

const toast = useToast()
const { confirm } = useConfirm()
const sidebar = useSidebar()
/** 出错：同时只留最新的一条 */
const fail = (e: unknown) =>
  toast.show({ message: (e as Error).message, icon: 'i-jannchie-alert-circle', tone: 'danger', key: 'error', duration: 8000 })

/** 侧栏宽度，拖边线调 */
const sideWidth = ref(232)
/** 窄屏上编排面板放不下，改成抽屉：点了才开，不跟着宽屏记住的开合 */
const roomy = useMediaQuery('(min-width: 1024px)')
const drawer = ref(false)
const inspecting = computed({
  get: () => (roomy.value ? inspector.value : drawer.value),
  set: v => (roomy.value ? (inspector.value = v) : (drawer.value = v)),
})

const CHORD_MODES = [
  { value: 'symbol', label: '和弦名' },
  { value: 'degree', label: '级数' },
  { value: 'both', label: '都显示' },
] as const

async function refreshJobs() {
  try {
    jobs.value = await api.jobs()
  } catch (e) {
    fail(e)
  }
}

let poll = 0
async function select(id: string | null) {
  engine.unload()
  gp.value = null
  selected.value = id
  location.hash = id ?? ''
  analysis.value = null
  parts.value = []
  downloads.value = []
  job.value = null
  clearTimeout(poll)
  if (!id) return
  await track(id)
}

async function track(id: string) {
  try {
    const j = await api.job(id)
    if (selected.value !== id) return
    job.value = j
    if (j.kind === 'score') {
      // 组件和谱一起等，换上去时一步到位
      const [info] = await Promise.all([api.score(id), loadGpView()])
      const bytes = info.tex == null ? await api.scoreFile(id) : new TextEncoder().encode(info.tex)
      if (selected.value === id) gp.value = { id, name: j.title, bytes, info }
    } else if (j.state === 'done') {
      opts.value = { ...DEFAULT_OPTS, ...(j.options ?? {}) }
      const [a, ps, files] = await Promise.all([api.analysis(id), api.parts(id), api.files(id)])
      if (selected.value !== id) return
      parts.value = ps
      audioJob.value = files.audio_job ?? ''
      downloads.value = files.downloads
      analysis.value = a
      refreshJobs()
      engine.load(id, a, ps, files.audio)
    } else if (j.state !== 'error') {
      poll = window.setTimeout(() => track(id), 800)
    }
  } catch (e) {
    fail(e)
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
    fail(e)
  } finally {
    uploading.value = false
  }
}

async function linkRecording(source: string) {
  const id = selected.value
  if (!id || !analysis.value) return
  await arrangeWith(async () => {
    const files = await api.linkAudio(id, source || null)
    if (selected.value !== id || !analysis.value) return
    const position = engine.time()
    const resume = engine.state.playing
    audioJob.value = files.audio_job ?? ''
    downloads.value = files.downloads
    await engine.load(id, analysis.value, parts.value, files.audio)
    if (selected.value !== id) return
    engine.seek(position)
    if (resume) engine.play()
  })
}

async function remove({ id }: { id: string }) {
  const { title, kind, collection } = jobs.value.find(j => j.id === id)!
  const message = collection ? '只从曲库移除，原来的文件还在。'
    : kind === 'score' ? '曲库里存的这份谱会删掉，无法恢复。' : '音频、分轨和编排修改都会删掉，无法恢复。'
  const yes = await confirm({ title: `删除「${title}」？`, message, confirmLabel: '删除', danger: true })
  if (!yes) return
  try {
    await api.remove(id)
    if (selected.value === id) select(null)
  } catch (e) {
    fail(e)
  }
  refreshJobs()
}

/** 等后端编排：期间 FixBar 显示忙；出错弹提示 */
async function arrangeWith(task: () => Promise<void>) {
  arranging.value = true
  try {
    await task()
  } catch (e) {
    fail(e)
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

/** 歌词对齐完（或清掉了）：后端已经重新编排，取新的编排结果和声部 */
function lyricsChanged() {
  const id = selected.value
  if (!id) return
  return arrangeWith(async () => {
    const [a, ps] = await Promise.all([api.analysis(id), api.parts(id)])
    apply(id, a, ps)
  })
}

/** 换掉一个声部 */
const withPart = (p: Part) => parts.value.map(x => (x.id === p.id ? p : x))

async function makeLead(patch: Partial<JobOptions>) {
  const id = selected.value
  const previous = analysis.value
  await rearrange(patch)
  if (selected.value !== id || analysis.value === previous) return
  view.value = 'score'
  if (analysis.value?.solo_source) engine.applyPreset('solo')
}

function rearrange(patch: Partial<JobOptions>) {
  const id = selected.value
  if (!id || !analysis.value) return
  const next = { ...opts.value, ...patch }
  return arrangeWith(async () => {
    const a = await api.arrange(id, next)
    if (selected.value !== id) return
    opts.value = next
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

/** 曲子的信息写成标题下的一行 */
const factLine = computed(() => {
  const a = analysis.value
  if (!a) return []
  const root = prettyKey(a.key.name.replace(/m$/, ''))
  const unsure = a.key.confidence < 0.5
  const cents = Math.round(a.tuning * 100)
  return [
    { label: '调性', value: `${root} ${a.key.mode === 'major' ? '大调' : '小调'}${unsure ? '?' : ''}`, title: unsure ? '大小调区分不确定' : '' },
    { label: '速度', value: `♩ = ${Math.round(a.tempo)}` },
    { label: '拍号', value: `${a.grid.beats_per_bar}/4` },
    { label: '小节', value: `${a.bars.filter(b => !b.pickup).length} 小节` },
    { label: '音准', value: `${cents >= 0 ? '+' : ''}${cents}¢` },
  ]
})

function onDrop(e: DragEvent) {
  dragging.value = false
  upload(e.dataTransfer?.files)
}

onMounted(async () => {
  await refreshJobs()
  if (selected.value) track(selected.value)
})

let refresh = 0
watch(jobs, list => {
  clearTimeout(refresh)
  // 列表里还有在跑的任务就持续刷新进度
  if (list.some(j => j.state === 'running' || j.state === 'queued')) refresh = window.setTimeout(refreshJobs, 1500)
})

const percent = computed(() => Math.round((job.value?.progress ?? 0) * 100))
/** 宽屏上收起曲库；没有打开的曲子时总是展开 */
const collapsed = computed(() => sideCollapsed.value && !!analysis.value)

const inputEl = ref<HTMLInputElement>()
const pick = () => inputEl.value?.click()
function onPick() {
  upload(inputEl.value?.files)
  // 清掉，下次选同一个文件也触发 change
  if (inputEl.value) inputEl.value.value = ''
}
</script>

<template>
  <div
    class="shell"
    :style="{ '--sidebar-w': `${sideWidth}px` }"
    @dragover.prevent="dragging = true"
    @dragleave.self="dragging = false"
    @drop.prevent="onDrop"
  >
    <Library
      :class="{ 'md:hidden': collapsed }"
      name="扒谱"
      add-label="添加歌曲或乐谱"
      :jobs="jobs"
      :selected="selected"
      :uploading="uploading"
      :collapsible="!!analysis"
      @select="select"
      @remove="remove"
      @upload="pick"
      @collapse="sideCollapsed = true"
    />
    <RResizeHandle v-if="!collapsed" v-model="sideWidth" label="曲库宽度" :min="200" :max="400" storage-key="bapu.sideWidth" />

    <GpView v-if="gp" :key="gp.id" :id="gp.id" :name="gp.name" :bytes="gp.bytes" :warnings="gp.info.warnings" :audio="gp.info.audio" :load-audio="audio => api.scoreAudio(gp!.id, audio)" @error="fail" />
    <main v-else class="shell__panel" :class="{ 'md:ml-2': collapsed }">
      <div v-if="analysis && selected" class="page">
        <div class="page-top">
          <header class="page-header">
            <div class="page-header__title flex-[1_1_16rem]">
              <RButton class="shell__menu" icon="i-jannchie-menu" label="曲库" size="sm" @click="sidebar.show()" />
              <RButton v-if="sideCollapsed" class="self-center max-md:hidden" icon="i-jannchie-panel-left-open" label="展开曲库" size="sm" @click="sideCollapsed = false" />
              <div class="min-w-0">
                <h1 class="page-title truncate">{{ analysis.title }}</h1>
                <dl class="facts num">
                  <div v-for="f in factLine" :key="f.label" v-tooltip="f.title || f.label">
                    <dt class="sr-only">{{ f.label }}</dt>
                    <dd>{{ f.value }}</dd>
                  </div>
                </dl>
              </div>
            </div>
            <div class="page-header__actions">
              <div v-if="analysis.midi_input && recordings.length > 1" class="flex items-center gap-2">
                <span class="text-text-2">原曲</span>
                <RSelect v-model="recording" class="max-w-56" :options="recordings" :disabled="arranging" label="关联原曲" size="sm" align="end" />
              </div>
              <LyricsMenu v-if="!analysis.midi_input" :job-id="selected" :has-lyrics="!!analysis.has_lyrics" @changed="lyricsChanged" />
              <DownloadMenu :job-id="selected" :downloads="downloads" />
              <RButton
                v-tooltip="'编排修正、主旋律与吉他谱'"
                size="sm"
                :icon="arranging ? 'spinner' : 'i-jannchie-sliders'"
                :pressed="inspecting"
                @click="inspecting = !inspecting"
              >
                编排<span v-if="tweaked && !inspecting" class="dot dot--info" role="img" aria-label="改过" />
              </RButton>
            </div>
          </header>
          <div class="page-toolbar">
            <RSegmented v-model="view" :options="VIEWS" label="视图" size="sm" />
            <span class="toolbar-sep" aria-hidden="true" />
            <div id="view-tools" class="min-w-0 flex flex-1 items-center gap-2">
              <RSegmented v-if="view === 'chords'" v-model="chordMode" :options="CHORD_MODES" label="和弦显示" size="sm" />
            </div>
          </div>
        </div>

        <div class="page-body">
          <ScoreView v-if="view === 'score' && selected" :id="selected" :key="selected" :analysis="analysis" :busy="arranging"
            :pins="job?.options?.string_overrides === undefined ? undefined : opts.string_overrides" @change="rearrange" />
          <ChordChart v-else-if="view === 'chords'" :analysis="analysis" :chord-mode="chordMode" />
          <PianoRoll v-else :analysis="analysis" :parts="parts" @edit="editPart" @reset="resetPart" />
        </div>
      </div>

      <div v-else class="page">
        <header class="page-header md:hidden">
          <RButton class="shell__menu" icon="i-jannchie-menu" label="曲库" size="sm" @click="sidebar.show()" />
        </header>
        <div v-if="!selected" class="empty-state flex-1">
          <span class="empty-icon"><span class="i-jannchie-file-music" aria-hidden="true" /></span>
          <p class="empty-title">拖入一首歌</p>
          <p class="empty-text">mp3 / m4a / wav / flac / mid / gp / gp3 / gp4 / gp5 / gpx / Guitar Pro 导出的 pdf</p>
          <RButton variant="primary" icon="i-jannchie-upload" :loading="uploading" @click="pick">添加音频、MIDI 或吉他谱</RButton>
        </div>
        <div v-else-if="job?.state === 'error'" class="empty-state flex-1">
          <span class="empty-icon empty-icon--danger"><span class="i-jannchie-alert-triangle" aria-hidden="true" /></span>
          <p class="empty-title">{{ job.title }}</p>
          <p class="empty-text">处理失败：{{ job.stage }}</p>
        </div>
        <div v-else-if="job && job.state !== 'done'" class="empty-state flex-1">
          <p class="empty-title">{{ job.title }}</p>
          <p class="empty-text">{{ job.stage }}</p>
          <div class="w-[min(20rem,70vw)]">
            <div class="progress" role="progressbar" :aria-label="job.stage" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="percent">
              <span class="progress__fill" :style="{ width: `${percent}%` }" />
            </div>
          </div>
          <p class="empty-text num">{{ percent }}%</p>
        </div>
      </div>
    </main>

    <aside v-if="roomy && inspector && analysis && selected" class="side-pane w-76" aria-label="编排">
      <header class="side-pane__head">
        <h2 class="side-pane__title">编排</h2>
        <RButton icon="i-jannchie-panel-right-close" label="收起" size="sm" @click="inspector = false" />
      </header>
      <div class="side-pane__body">
        <Inspector :key="selected" :analysis="analysis" :parts="parts" :opts="opts" :busy="arranging" @change="rearrange" @lead="makeLead" />
      </div>
    </aside>

    <footer v-if="openingScore" class="shell__bottom bottom-wait" />
    <Transport v-else-if="!gp" class="shell__bottom" :analysis="analysis" />
  </div>

  <RDialog v-if="!roomy && analysis && selected" v-model:open="drawer" title="编排" close-label="关闭" placement="right" size="sm">
    <Inspector :key="selected" :analysis="analysis" :parts="parts" :opts="opts" :busy="arranging" @change="rearrange" @lead="makeLead" />
  </RDialog>

  <input ref="inputEl" type="file" accept="audio/*,.m4a,.mid,.midi,.gp,.gp3,.gp4,.gp5,.gpx,.pdf" hidden @change="onPick" />
  <div v-if="dragging" class="veil"><span>松手打开</span></div>

  <RToastHost />
  <RMenuHost />
  <RConfirmHost confirm-label="确定" cancel-label="取消" />
</template>

<style scoped>
/* 和谱面的播放栏一样高 */
.bottom-wait {
  min-height: 4.5rem;
}

.toolbar-sep {
  width: 1px;
  height: 1rem;
  background: var(--line);
}

/* 标题下一行小字：G 大调 · ♩ = 120 · 4/4 · 118 小节 · +4¢ */
.facts {
  display: flex;
  flex-wrap: wrap;
  margin: 0;
  font-size: 0.75rem;
  color: var(--text-3);
}

.facts div {
  display: flex;
}

.facts div + div::before {
  margin: 0 0.5rem;
  content: '·';
}

.facts dd {
  margin: 0;
  white-space: nowrap;
}

.veil {
  position: fixed;
  inset: 0;
  z-index: var(--z-overlay);
  display: grid;
  place-items: center;
  background: var(--scrim);
  pointer-events: none;
}

.veil span {
  padding: 1rem 1.5rem;
  border-radius: var(--radius-lg);
  background: var(--pop);
  font-weight: 500;
}

/* 窄屏上页头折成好几行，粘在顶上会占掉大半个面板，谱面只剩一条缝 */
@media (max-width: 860px) {
  .page-top {
    position: static;
  }
}
</style>
