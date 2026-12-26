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
  /** 挂在这个音上的字（对齐了歌词才有）；没有：接着唱前一个字，或没有歌词 */
  lyric?: string
}

/** 编排结果（analysis.json）：随编排选项变，重新编排后整份换新的 */
export interface GuitarPosition {
  id: string
  tick: number
  end: number
  pitch: number
  string: number
  fret: number
  choices: Record<string, number>
  fixed: boolean
}

export interface Analysis {
  positions?: GuitarPosition[]
  midi_input?: boolean
  solo_source?: string
  solo_count?: number
  title: string
  duration: number
  tuning: number
  key: { tonic: number; mode: 'major' | 'minor'; name: string; confidence: number }
  tempo: number
  /** 实测速度：没按指定 BPM 或倍数改过的。旧任务没有 */
  detected_tempo?: number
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
  /** 旋律按对齐好的歌词修正过、挂了字 */
  has_lyrics?: boolean
}

/** 歌词：原文和对齐状态。none 没有歌词；aligning 后台对齐中；done 对齐好了；error 失败或过期 */
export interface Lyrics {
  text: string
  state: 'none' | 'aligning' | 'done' | 'error'
  stage?: string
  progress?: number
  syllables: { text: string; line: number; start: number; end: number }[]
}

/** 转写出来的一个声部：名字和原始音符。哪一版见 Analysis.notes_version */
export interface Part {
  drums?: boolean
  /** General MIDI 音色号 */
  program: number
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
  audio_job?: string | null
  audio: AudioFile[]
  downloads: Download[]
}

export interface JobOptions {
  string_overrides?: Record<string, number>
  melody_source?: string
  melody_mode?: 'smooth' | 'highest'
  max_fret?: number
  octave?: number
  fewer_shifts?: boolean
  fewer_skips?: boolean
  tempo_factor?: number
  /** 指定速度（BPM）；null 用实测速度。优先于 tempo_factor */
  bpm?: number | null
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
  /** audio 要扒谱的录音，midi，score 现成的吉他谱（PDF、Guitar Pro） */
  kind: 'audio' | 'midi' | 'score'
  /** 批量导入的谱属于哪一套，曲库里单独列一组；自己传的是空的 */
  collection?: string
  id: string
  title: string
  state: 'queued' | 'running' | 'done' | 'error'
  stage: string
  progress: number
  options?: JobOptions
}

export type BarWarning = { bar: number; text: string }

/** 能跟着谱放的录音（演奏示范、伴奏）。谱上第 t 秒在录音的 offset + t × scale 秒；offset 为 null 是没对齐 */
export interface ScoreAudio {
  id: string
  label: string
  offset: number | null
  scale: number
}

/** 曲库里的吉他谱。tex 是 PDF 还原出的 alphaTex；Guitar Pro 文件是 null，去 scoreFile 取原文件 */
export interface ScoreInfo {
  tex: string | null
  warnings: BarWarning[]
  audio: ScoreAudio[]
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

async function bytes(url: string): Promise<Uint8Array> {
  const res = await fetch(url)
  if (!res.ok) await json(res)
  return new Uint8Array(await res.arrayBuffer())
}

export const api = {
  linkAudio: (id: string, audioJob: string | null) =>
    fetch(`/api/jobs/${id}/audio`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ audio_job: audioJob }),
    }).then(r => json<JobFiles>(r)),
  jobs: () => fetch('/api/jobs').then(r => json<Job[]>(r)),
  job: (id: string) => fetch(`/api/jobs/${id}`).then(r => json<Job>(r)),
  upload: (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return fetch('/api/jobs', { method: 'POST', body: fd }).then(r => json<{ id: string }>(r))
  },
  score: (id: string) => fetch(`/api/jobs/${id}/score`).then(r => json<ScoreInfo>(r)),
  scoreFile: (id: string) => bytes(`/api/jobs/${id}/score/file`),
  scoreAudio: (id: string, audio: string) => bytes(`/api/jobs/${id}/score/audio/${audio}`),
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
  lyrics: (id: string) => fetch(`/api/jobs/${id}/lyrics`).then(r => json<Lyrics>(r)),
  /** 存歌词（纯文本或 LRC），后端在后台对齐到主唱，完成后重新编排；空文本即删除歌词 */
  saveLyrics: (id: string, text: string) =>
    fetch(`/api/jobs/${id}/lyrics`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    }).then(r => json<Lyrics>(r)),
  files: (id: string) => fetch(`/api/jobs/${id}/files`).then(r => json<JobFiles>(r)),
  file: (id: string, name: string) => `/api/jobs/${id}/files/${name}`,
}

/** 调名里的 b、# 换成 ♭、♯ */
export const prettyKey = (k: string) => k.replace('b', '♭').replace('#', '♯')
