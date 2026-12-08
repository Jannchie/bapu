export interface ScoreEvent {
  start: number
  dur: number
  pitch: number | null
  tie_start: boolean
  tie_end: boolean
  triplet: boolean
}

export interface ChordInfo {
  start: number
  end: number
  root: number | null
  quality: string
  bass: number | null
  label: string
  symbol: string
  degree: string
}

/** 小节里的和弦：start 是小节内 tick，time 是起点的秒数 */
export interface BarChord extends ChordInfo {
  time: number
}

export interface Bar {
  index: number
  start_beat: number
  beats: number
  time: number
  pickup: boolean
  events: Record<string, ScoreEvent[]>
  chords: BarChord[]
}

export interface NoteData {
  onset: number
  offset: number
  pitch: number
  velocity: number
}

/** 编排结果（analysis.json）：随编排选项变，重新编排后整份换新的 */
export interface Analysis {
  title: string
  duration: number
  tuning: number
  key: { tonic: number; mode: 'major' | 'minor'; name: string; confidence: number }
  tempo: number
  grid: { beats: number[]; beats_per_bar: number; bar_starts: number[]; tempo: number }
  ticks_per_beat: number
  chords: ChordInfo[]
  bars: Bar[]
  /** 乐谱，alphaTex 文本：每个声部一轨。旧任务没有，重新编排后才有 */
  alphatex?: string | null
  /** 这次编排用的是哪一版音符（/parts 给的），变了要重取 /parts。旧任务没有 */
  notes_version?: string
  /** 有没有「保留经过音」的版本可选：旧任务没有，手改过的旋律也不再用。旧的编排结果没有这一项 */
  detail_available?: boolean
}

/** 转写出来的一个声部：名字和原始音符。哪一版见 Analysis.notes_version */
export interface Part {
  id: string
  label: string
  /** 旋律声部：简谱、旋律 MIDI 写的是它 */
  melody: boolean
  /** 音符手改过（存在后端的 edits.json），不再是模型结果 */
  edited: boolean
  notes: NoteData[]
}

/** 能播放的一条音频：原曲或一条分轨 */
export interface AudioFile {
  id: string
  label: string
  /** 取文件用的名字，交给 api.file() */
  name: string
  /** 分轨预设默认打开（这几轨加起来是原曲） */
  mix: boolean
}

export interface Download {
  name: string
  label: string
}

/** 这首歌有哪些文件，后端列的：混音器的音频轨和下载菜单都照它来 */
export interface JobFiles {
  audio: AudioFile[]
  downloads: Download[]
}

export interface JobOptions {
  tempo_factor?: number
  beats_per_bar?: number | null
  bar_shift?: number
  key_override?: string | null
  detail?: boolean
}

/** 改声部音符的结果：重新编排后的 analysis，和这个声部现在的样子 */
export interface PartEdit {
  analysis: Analysis
  part: Part
}

export interface Job {
  id: string
  title: string
  state: 'queued' | 'running' | 'done' | 'error'
  stage: string
  progress: number
  options?: JobOptions
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let msg = res.statusText
    try {
      msg = (await res.json()).detail ?? msg
    } catch {}
    throw new Error(msg)
  }
  return res.json()
}

export const api = {
  jobs: () => fetch('/api/jobs').then(r => json<Job[]>(r)),
  job: (id: string) => fetch(`/api/jobs/${id}`).then(r => json<Job>(r)),
  upload: (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return fetch('/api/jobs', { method: 'POST', body: fd }).then(r => json<{ id: string }>(r))
  },
  remove: (id: string) => fetch(`/api/jobs/${id}`, { method: 'DELETE' }).then(r => json(r)),
  analysis: (id: string) => fetch(`/api/jobs/${id}/analysis`).then(r => json<Analysis>(r)),
  arrange: (id: string, opts: JobOptions & { title?: string }) =>
    fetch(`/api/jobs/${id}/arrange`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(opts),
    }).then(r => json<Analysis>(r)),
  parts: (id: string) => fetch(`/api/jobs/${id}/parts`).then(r => json<Part[]>(r)),
  /** 用改后的全部音符代替一个声部，后端重新编排，返回新的编排结果和这个声部现在的样子（改回模型结果就不算改过） */
  editPart: (id: string, part: string, notes: NoteData[]) =>
    fetch(`/api/jobs/${id}/parts/${part}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(notes),
    }).then(r => json<PartEdit>(r)),
  /** 丢掉一个声部的手改，回到模型结果 */
  resetPart: (id: string, part: string) =>
    fetch(`/api/jobs/${id}/parts/${part}`, { method: 'DELETE' }).then(r => json<PartEdit>(r)),
  files: (id: string) => fetch(`/api/jobs/${id}/files`).then(r => json<JobFiles>(r)),
  file: (id: string, name: string) => `/api/jobs/${id}/files/${name}`,
}

/** 调名里的 b、# 换成 ♭、♯ */
export const prettyKey = (k: string) => k.replace('b', '♭').replace('#', '♯')
