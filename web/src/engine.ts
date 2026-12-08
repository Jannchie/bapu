import { reactive } from 'vue'
import { Soundfont } from 'smplr'
import { api, type Analysis, type AudioFile, type Part } from './api'

/**
 * 播放引擎：原曲 + 各分轨 + 各声部的 MIDI（采样音色）+ 节拍器，全部走同一个 AudioContext，采样级同步。
 * 音频轨一次性排程；MIDI 与节拍器用前瞻调度器，只排未来一小段，暂停/拖动时能立刻停下。
 */

export interface TrackState {
  id: string
  label: string
  on: boolean
  volume: number
  loaded: boolean
}

interface MidiNote {
  time: number
  duration: number
  pitch: number
  velocity: number
}

type Inst = ReturnType<typeof Soundfont>

// MIDI 轨的音色（General MIDI 名）：按声部取，没列出的声部用钢琴
const MIDI_INSTRUMENT: Record<string, string> = {
  vocals: 'flute',
  bass: 'electric_bass_finger',
  guitar: 'electric_guitar_clean',
}

const instrumentOf = (part: string) => MIDI_INSTRUMENT[part] ?? 'acoustic_grand_piano'

const MIDI_PREFIX = 'midi_'
export const midiId = (part: string) => `${MIDI_PREFIX}${part}`
export const isMidi = (id: string) => id.startsWith(MIDI_PREFIX)
/** 轨的 id → 声部 / 分轨 id（MIDI 轨去掉前缀） */
export const partOf = (id: string) => (isMidi(id) ? id.slice(MIDI_PREFIX.length) : id)

export const PRESETS = {
  source: { label: '原曲' },
  stems: { label: '分轨' },
  midi: { label: 'MIDI' },
  compare: { label: '对照' },
} as const
export type Preset = keyof typeof PRESETS

/** 预设打开哪些轨：对照 = 除人声外的分轨 + 旋律 MIDI（melody 是旋律声部的 id），用 MIDI 代替歌手，最容易听出扒错的音 */
function presetOn(p: Preset, ids: string[], mix: Set<string>, melody: string | undefined): string[] {
  switch (p) {
    case 'source':
      return ['source']
    case 'stems':
      return ids.filter(id => mix.has(id))
    case 'midi':
      return ids.filter(isMidi)
    case 'compare':
      return [...ids.filter(id => mix.has(id) && id !== 'vocals'), ...(melody ? [midiId(melody)] : [])]
  }
}

const LOOKAHEAD = 0.6
const LOOKAHEAD_HIDDEN = 2 // 后台标签页的定时器会被限流到约 1 秒一次，前瞻要更长
const TICK_MS = 50

/** 按拍位置换算秒，网格外按两端拍长外推（与后端 BeatGrid.beat_time 一致）。 */
function beatTime(beats: number[], pos: number): number {
  const n = beats.length
  if (pos <= 0) return beats[0] + pos * (beats[1] - beats[0])
  if (pos >= n - 1) return beats[n - 1] + (pos - n + 1) * (beats[n - 1] - beats[n - 2])
  const i = Math.floor(pos)
  return beats[i] + (pos - i) * (beats[i + 1] - beats[i])
}

/** 谱面上的音（量化后、连音线合并）换回秒，听到的就是谱上写的。 */
function scoreNotes(a: Analysis, part: string): MidiNote[] {
  const tpb = a.ticks_per_beat
  const beats = a.grid.beats
  const out: MidiNote[] = []
  let cur: { start: number; end: number; pitch: number } | null = null
  const flush = () => {
    if (!cur) return
    const t0 = beatTime(beats, cur.start / tpb)
    out.push({ time: t0, duration: beatTime(beats, cur.end / tpb) - t0, pitch: cur.pitch, velocity: 90 })
    cur = null
  }
  for (const bar of a.bars) {
    for (const e of bar.events[part] ?? []) {
      const start = bar.start_beat * tpb + e.start
      if (e.pitch === null) {
        flush()
        continue
      }
      if (e.tie_end && cur && cur.pitch === e.pitch) cur.end = start + e.dur
      else {
        flush()
        cur = { start, end: start + e.dur, pitch: e.pitch }
      }
      if (!e.tie_start) flush()
    }
  }
  flush()
  return out
}

function rawNotes(part: Part): MidiNote[] {
  return part.notes
    .map(n => ({ time: n.onset, duration: n.offset - n.onset, pitch: n.pitch, velocity: n.velocity }))
    .sort((x, y) => x.time - y.time)
}

export class Engine {
  ctx = new AudioContext()
  private buffers = new Map<string, AudioBuffer>()
  private gains = new Map<string, GainNode>()
  private sources: AudioScheduledSourceNode[] = []
  private insts = new Map<string, Inst>()
  private instReady = new Set<string>()
  private midi = new Map<string, MidiNote[]>()
  private cursors = new Map<string, number>()
  private clickCursor = 0
  private timer = 0
  private startedAt = 0
  private offset = 0
  private analysis: Analysis | null = null
  private parts: Part[] = []
  private mix = new Set<string>() // 分轨预设打开的音频轨（后端 /files 的 mix）
  private loadToken = 0

  state = reactive({
    playing: false,
    duration: 0,
    loading: false,
    tracks: [] as TrackState[],
  })

  /** 音频轨按后端列的文件来，MIDI 轨按转写的声部来，名字也是后端给的，都不写死。 */
  async load(jobId: string, analysis: Analysis, parts: Part[], audio: AudioFile[]) {
    this.stop()
    const token = ++this.loadToken
    this.buffers.clear()
    this.offset = 0
    this.state.duration = analysis.duration
    this.state.loading = true
    this.setParts(parts)
    this.mix = new Set(audio.filter(a => a.mix).map(a => a.id))
    this.state.tracks = [
      ...audio.map(({ id, label, mix }) => ({ id, label, on: mix, volume: 1, loaded: false })),
      ...this.parts.map(p => ({
        id: midiId(p.id),
        label: p.label,
        on: false,
        volume: 0.8,
        loaded: this.instReady.has(midiId(p.id)),
      })),
      { id: 'click', label: '节拍器', on: false, volume: 0.7, loaded: true },
    ]
    this.setAnalysis(analysis)
    this.loadInstruments(this.parts.map(p => p.id))
    await Promise.all(
      audio.map(async ({ id, name }) => {
        try {
          const res = await fetch(api.file(jobId, name))
          if (!res.ok) throw new Error(String(res.status))
          const buf = await this.ctx.decodeAudioData(await res.arrayBuffer())
          if (token !== this.loadToken) return
          this.buffers.set(id, buf)
          const ts = this.state.tracks.find(x => x.id === id)
          if (ts) ts.loaded = true
        } catch {
          // 列出来但拿不到的分轨（后端还没提供）：从混音器里拿掉
          if (token === this.loadToken) this.state.tracks = this.state.tracks.filter(x => x.id !== id)
        }
      }),
    )
    if (token === this.loadToken) this.state.loading = false
  }

  /** 音色只加载一次，换曲子时复用。 */
  private loadInstruments(parts: string[]) {
    for (const part of parts) {
      const id = midiId(part)
      if (this.insts.has(id)) continue
      const inst = Soundfont(this.ctx, { instrument: instrumentOf(part), destination: this.gain(id) })
      this.insts.set(id, inst)
      inst.load.then(() => {
        this.instReady.add(id)
        const t = this.state.tracks.find(x => x.id === id)
        if (t) t.loaded = true
      })
    }
  }

  private previews = new Map<string, Inst>()

  /** 试听一个音：编辑卷帘时选中、改音高用。不经混音器，MIDI 轨关着也听得到 */
  audition(part: string, pitch: number) {
    let inst = this.previews.get(part)
    if (!inst) {
      inst = Soundfont(this.ctx, { instrument: instrumentOf(part) })
      this.previews.set(part, inst)
    }
    this.ctx.resume()
    inst.stop()
    inst.load.then(() => inst.start({ note: pitch, velocity: 90, duration: 0.45 }))
  }

  /** 换声部的音符（声部本身不变），之后要再 setAnalysis。旋律排在最前 */
  setParts(parts: Part[]) {
    this.parts = [...parts].sort((a, b) => Number(b.melody) - Number(a.melody))
  }

  setAnalysis(a: Analysis) {
    this.analysis = a
    this.midi.clear()
    // 旋律播谱面上写的音（量化后），听到的就是谱；其他声部播原始转写
    for (const p of this.parts) this.midi.set(midiId(p.id), p.melody ? scoreNotes(a, p.id) : rawNotes(p))
    if (this.state.playing) this.seek(this.time())
  }

  private presetTracks(p: Preset): string[] {
    return presetOn(p, this.state.tracks.map(t => t.id), this.mix, this.parts.find(x => x.melody)?.id)
  }

  time(): number {
    if (!this.state.playing) return this.offset
    return Math.max(0, Math.min(this.ctx.currentTime - this.startedAt + this.offset, this.state.duration))
  }

  private gain(id: string): GainNode {
    let g = this.gains.get(id)
    if (!g) {
      g = this.ctx.createGain()
      g.connect(this.ctx.destination)
      this.gains.set(id, g)
    }
    const t = this.state.tracks.find(x => x.id === id)
    g.gain.value = t && t.on ? t.volume : 0
    return g
  }

  applyMix() {
    for (const t of this.state.tracks) this.gain(t.id)
  }

  applyPreset(p: Preset) {
    const on = this.presetTracks(p)
    for (const t of this.state.tracks) if (t.id !== 'click') t.on = on.includes(t.id)
    this.applyMix()
  }

  currentPreset(): Preset | null {
    const on = this.state.tracks.filter(t => t.on && t.id !== 'click').map(t => t.id).sort().join()
    const ids = this.state.tracks.map(t => t.id)
    for (const k of Object.keys(PRESETS) as Preset[]) if (this.presetTracks(k).filter(id => ids.includes(id)).sort().join() === on) return k
    return null
  }

  play() {
    if (this.state.playing) return
    this.ctx.resume()
    const when = this.ctx.currentTime + 0.05
    const from = this.offset >= this.state.duration - 0.05 ? 0 : this.offset
    for (const [id, buf] of this.buffers) {
      const src = this.ctx.createBufferSource()
      src.buffer = buf
      src.connect(this.gain(id))
      src.start(when, from)
      this.sources.push(src)
    }
    this.startedAt = when
    this.offset = from
    for (const [id, notes] of this.midi) this.cursors.set(id, lowerBound(notes, from))
    this.clickCursor = lowerBound((this.analysis?.grid.beats ?? []).map(time => ({ time })), from)
    this.state.playing = true
    this.pump()
    this.timer = window.setInterval(() => this.pump(), TICK_MS)
  }

  /** 把 [现在, 现在 + LOOKAHEAD) 内要响的 MIDI 音和节拍器交给音频线程。 */
  private pump() {
    const ahead = document.hidden ? LOOKAHEAD_HIDDEN : LOOKAHEAD
    const horizon = this.ctx.currentTime - this.startedAt + this.offset + ahead
    const toCtx = (t: number) => this.startedAt + (t - this.offset)
    for (const [id, notes] of this.midi) {
      const inst = this.insts.get(id)
      let i = this.cursors.get(id) ?? 0
      while (i < notes.length && notes[i].time < horizon) {
        const n = notes[i]
        if (inst) inst.start({ note: n.pitch, velocity: n.velocity, time: toCtx(n.time), duration: Math.max(0.05, n.duration) })
        i++
      }
      this.cursors.set(id, i)
    }
    const a = this.analysis
    if (!a) return
    const beats = a.grid.beats
    const out = this.gain('click')
    while (this.clickCursor < beats.length && beats[this.clickCursor] < horizon) {
      const idx = this.clickCursor++
      if (beats[idx] < 0) continue
      const start = toCtx(beats[idx])
      const osc = this.ctx.createOscillator()
      osc.frequency.value = a.grid.bar_starts.includes(idx) ? 1760 : 1100
      const env = this.ctx.createGain()
      env.gain.setValueAtTime(0.5, start)
      env.gain.exponentialRampToValueAtTime(0.001, start + 0.05)
      osc.connect(env).connect(out)
      osc.start(start)
      osc.stop(start + 0.06)
      this.sources.push(osc)
    }
  }

  pause() {
    if (!this.state.playing) return
    this.offset = this.time()
    this.halt()
  }

  stop() {
    this.halt()
    this.offset = 0
  }

  toggle() {
    this.state.playing ? this.pause() : this.play()
  }

  seek(t: number) {
    const wasPlaying = this.state.playing
    if (wasPlaying) this.halt()
    this.offset = Math.max(0, Math.min(t, this.state.duration))
    if (wasPlaying) this.play()
  }

  private halt() {
    clearInterval(this.timer)
    for (const s of this.sources) {
      try {
        s.stop()
      } catch {}
      s.disconnect()
    }
    this.sources = []
    for (const inst of this.insts.values()) inst.stop()
    this.state.playing = false
  }
}

function lowerBound(items: { time: number }[], t: number): number {
  let lo = 0
  let hi = items.length
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (items[mid].time < t) lo = mid + 1
    else hi = mid
  }
  return lo
}

export const engine = new Engine()

if (import.meta.env.DEV) (window as unknown as { __engine: Engine }).__engine = engine
