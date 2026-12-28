import { reactive } from 'vue'
import { Soundfont } from 'smplr'
import SignalsmithStretch, { type StretchNode } from 'signalsmith-stretch'
import { api, type Analysis, type AudioFile, type Part } from './api'
import { SmoothTime } from './smooth'

/**
 * 播放引擎：原曲 + 各分轨 + 各声部的 MIDI（采样音色）+ 节拍器，全部走同一个 AudioContext，采样级同步。
 * 音频轨一次性排程；MIDI 与节拍器用前瞻调度器，只排未来一小段，暂停/拖动时能立刻停下。
 *
 * 变速播放（state.rate）不变调：音频轨按倍速放（音高跟着变），汇到一个变调节点（Signalsmith Stretch，实时输入模式）
 * 把音高移回去，一个节点管所有音频轨，不用另存一份拉伸过的音频。MIDI 和节拍器本来就能按任意速度排，
 * 只是要晚同样的时间出声（变调节点的延迟），和音频轨对齐。原速时两条路都直连，没有延迟。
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

// MIDI 轨的音色。扒谱的声部固定用这几种，其余（MIDI 文件的轨）按 General MIDI 音色号归类
const MIDI_INSTRUMENT: Record<string, string> = {
  solo: 'electric_guitar_clean',
  vocals: 'flute',
  bass: 'electric_bass_finger',
  guitar: 'electric_guitar_clean',
  piano: 'acoustic_grand_piano',
  other: 'acoustic_grand_piano',
}

function programInstrument(program: number) {
  if (program >= 24 && program < 32) return 'electric_guitar_clean'
  if (program >= 32 && program < 40) return 'electric_bass_finger'
  if (program >= 40 && program < 56) return 'string_ensemble_1'
  if (program === 10) return 'music_box'
  if (program === 78) return 'whistle'
  if (program >= 64 && program < 80) return 'flute'
  return 'acoustic_grand_piano'
}

const MIDI_PREFIX = 'midi_'
export const midiId = (part: string) => `${MIDI_PREFIX}${part}`
export const isMidi = (id: string) => id.startsWith(MIDI_PREFIX)
/** 轨的 id → 声部 / 分轨 id（MIDI 轨去掉前缀） */
export const partOf = (id: string) => (isMidi(id) ? id.slice(MIDI_PREFIX.length) : id)

/** 分轨里拆得更细的轨 → 它属于哪个声部（MIDI 那边按声部分） */
const STEM_PART: Record<string, string> = { lead: 'vocals', backing: 'vocals', whistle: 'other', bells: 'other', ensemble: 'other' }
const stemPart = (id: string) => STEM_PART[id] ?? id

/** 听的是哪种来源：全是分轨 / 原曲，全是 MIDI，两种都有，或者什么都没开 */
export type Side = 'audio' | 'midi' | 'mixed' | null

export const PRESETS = {
  source: { label: '原曲' },
  stems: { label: '分轨' },
  backing: { label: '伴奏' },
  midi: { label: 'MIDI' },
  solo: { label: '主音' },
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
      return ids.filter(id => isMidi(id) && id !== midiId('solo'))
    case 'solo':
      return [midiId('solo')]
    case 'backing':
    case 'compare': {
      const accompaniment = ids.filter(id => mix.has(id) && !['vocals', 'lead', 'backing', 'whistle'].includes(id))
      return p === 'compare' && melody ? [...accompaniment, midiId(melody)] : accompaniment
    }
  }
}

/** 变速播放可选的倍数 */
const RATES = [0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 1, 1.1, 1.25, 1.5]
export const RATE_OPTIONS = RATES.map(r => ({ value: String(r), label: r === 1 ? '原速' : `${r}×` }))
/** 快（慢）d 档 */
export function nextRate(rate: number, d: number) {
  const i = RATES.indexOf(rate)
  return RATES[Math.max(0, Math.min(RATES.length - 1, (i < 0 ? RATES.indexOf(1) : i) + d))]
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

/** 谱上移了八度的声部，一个音该响什么音高。at 是它在谱上的位置（第几小节、小节内第几拍），没量化的声部没有 */
export type PitchShift = (pitch: number, at?: { bar: number; beat: number }) => number

/** 谱面上的音（量化后、连音线合并）换回秒，听到的就是谱上写的。 */
function scoreNotes(a: Analysis, part: string, shift: PitchShift = p => p): MidiNote[] {
  const tpb = a.ticks_per_beat
  const beats = a.grid.beats
  const out: MidiNote[] = []
  let cur: { start: number; end: number; pitch: number; sounds: number } | null = null
  const flush = () => {
    if (!cur) return
    const t0 = beatTime(beats, cur.start / tpb)
    out.push({ time: t0, duration: beatTime(beats, cur.end / tpb) - t0, pitch: cur.sounds, velocity: 90 })
    cur = null
  }
  for (const [index, bar] of a.bars.entries()) {
    for (const e of bar.events[part] ?? []) {
      const start = bar.start_beat * tpb + e.start
      if (e.pitch === null) {
        flush()
        continue
      }
      if (e.tie_end && cur && cur.pitch === e.pitch) cur.end = start + e.dur
      else {
        flush()
        cur = { start, end: start + e.dur, pitch: e.pitch, sounds: shift(e.pitch, { bar: index, beat: e.start / tpb }) }
      }
      if (!e.tie_start) flush()
    }
  }
  flush()
  return out
}

function rawNotes(part: Part, shift: PitchShift = p => p): MidiNote[] {
  return part.notes
    .map(n => ({ time: n.onset, duration: n.offset - n.onset, pitch: shift(n.pitch), velocity: n.velocity }))
    .sort((x, y) => x.time - y.time)
}

export class Engine {
  ctx = new AudioContext()
  private buffers = new Map<string, AudioBuffer>()
  private gains = new Map<string, GainNode>()
  /** 排了还没停的音源；短音（合成音、节拍器）响完自己从这里拿掉，长时间播放不会越积越多 */
  private sources = new Set<AudioScheduledSourceNode>()
  /** 军鼓、镲用的白噪声，第一次用到时做一份，之后每一下都截一段用 */
  private noise: AudioBuffer | null = null
  /** 当前曲子每小节第一拍的下标：节拍器强拍 */
  private downbeats = new Set<number>()
  private drums = new Set<string>()
  private insts = new Map<string, Inst>()
  private instReady = new Set<string>()
  private midi = new Map<string, MidiNote[]>()
  private shifts = new Map<string, PitchShift>()
  private cursors = new Map<string, number>()
  private clickCursor = 0
  private timer = 0
  private startedAt = 0
  private offset = 0
  private analysis: Analysis | null = null
  private parts: Part[] = []
  private mix = new Set<string>() // 分轨预设打开的音频轨（后端 /files 的 mix）
  private loadToken = 0
  /** 音频轨和 MIDI（含节拍器）各汇到一条总线，变速时两条总线走不同的路（见 route） */
  private audioBus = this.ctx.createGain()
  private midiBus = this.ctx.createGain()
  private stretch: StretchNode | null = null
  /** 变调节点的延迟（秒），建好节点时问一次 */
  private stretchLatency = 0
  private stretchLoading: Promise<StretchNode> | null = null
  private delay = this.ctx.createDelay(2)
  /** 现在这次播放出声比排程晚多少秒：变调节点的延迟，原速时为 0 */
  private latency = 0
  /** 声卡、蓝牙耳机的出声延迟（秒），见 heard() */
  private outputLag = 0
  private lagAt = 0
  private smooth = new SmoothTime()

  constructor() {
    this.delay.connect(this.ctx.destination)
    this.route()
  }

  state = reactive({
    playing: false,
    duration: 0,
    loading: false,
    tracks: [] as TrackState[],
    /** 播放倍数，换曲子不变 */
    rate: Number(localStorage.getItem('bapu.rate')) || 1,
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
    this.drums = new Set(parts.filter(p => p.drums).map(p => midiId(p.id)))
    this.mix = new Set(audio.filter(a => a.mix).map(a => a.id))
    const replaceGroup = (group: string, members: string[]) => {
      if (this.mix.has(group) && members.every(id => audio.some(a => a.id === id))) {
        this.mix.delete(group)
        members.forEach(id => this.mix.add(id))
      }
    }
    replaceGroup('other', ['whistle', 'bells', 'ensemble'])
    replaceGroup('vocals', ['lead', 'backing'])
    this.state.tracks = [
      ...audio.map(({ id, label }) => ({
        id, label, on: analysis.midi_input ? id === 'source' : this.mix.has(id), volume: 1, loaded: false,
      })),
      ...this.parts.map(p => ({
        id: midiId(p.id),
        label: p.label,
        on: !audio.length,
        volume: 0.8,
        loaded: !!p.drums || this.instReady.has(midiId(p.id)),
      })),
      { id: 'click', label: '节拍器', on: false, volume: 0.7, loaded: true },
    ]
    this.setAnalysis(analysis)
    this.loadInstruments(this.parts.filter(p => !p.drums).map(p => p.id))
    this.applyMix()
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
    if (token === this.loadToken) {
      this.state.loading = false
      if (!this.state.tracks.some(t => t.on)) this.applyPreset(this.buffers.size ? 'stems' : 'midi')
    }
  }

  /** 关掉这首：停下，放掉解码好的音频（一首歌近 1 GB），没下完的也不要了。轨道列表留着，免得底栏跳动 */
  unload() {
    this.stop()
    this.loadToken++
    this.buffers.clear()
    this.midi.clear()
    this.state.loading = false
  }

  private instrumentOf(part: string) {
    return MIDI_INSTRUMENT[part] ?? programInstrument(this.parts.find(p => p.id === part)?.program ?? 0)
  }

  /** 音色只加载一次，换曲子时复用。 */
  private loadInstruments(parts: string[]) {
    for (const part of parts) {
      const id = midiId(part)
      if (this.insts.has(id)) continue
      const inst = Soundfont(this.ctx, { instrument: this.instrumentOf(part), destination: this.gain(id) })
      this.insts.set(id, inst)
      inst.load.then(() => {
        this.instReady.add(id)
        const t = this.state.tracks.find(x => x.id === id)
        if (t) t.loaded = true
      }).catch(() => this.insts.delete(id))
    }
  }

  private previews = new Map<string, Inst>()

  /** 试听一个音：编辑卷帘时选中、改音高用。不经混音器，MIDI 轨关着也听得到 */
  audition(part: string, pitch: number) {
    let inst = this.previews.get(part)
    if (!inst) {
      inst = Soundfont(this.ctx, { instrument: this.instrumentOf(part) })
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
    this.downbeats = new Set(a.grid.bar_starts)
    this.midi.clear()
    const solo = midiId('solo')
    const tracks = this.state.tracks
    const index = tracks.findIndex(t => t.id === solo)
    if (a.solo_source) {
      if (index < 0) {
        tracks.splice(tracks.length - 1, 0, {
          id: solo, label: '主音吉他', on: false, volume: 0.8, loaded: this.instReady.has(solo),
        })
        this.loadInstruments(['solo'])
        this.applyMix()
      }
    } else if (index >= 0) {
      const wasOn = tracks[index].on
      tracks.splice(index, 1)
      if (wasOn) this.applyPreset('midi')
    }
    this.writeMidi(a)
  }

  /** 旋律播谱面上写的音（量化后），听到的就是谱；其他声部播原始转写 */
  private writeMidi(a: Analysis) {
    if (a.solo_source) this.midi.set(midiId('solo'), scoreNotes(a, 'solo', this.shifts.get('solo')))
    for (const p of this.parts) {
      const shift = this.shifts.get(p.id)
      this.midi.set(midiId(p.id), p.melody ? scoreNotes(a, p.id, shift) : rawNotes(p, shift))
    }
    if (this.state.playing) this.seek(this.time())
  }

  /** 谱面上移了八度的声部（按声部 id），MIDI 跟着谱走 */
  setShifts(shifts: Map<string, PitchShift>) {
    if (!shifts.size && !this.shifts.size) return
    this.shifts = shifts
    if (this.analysis && this.midi.size) this.writeMidi(this.analysis)
  }

  private presetTracks(p: Preset): string[] {
    const melody = this.analysis?.solo_source ? 'solo' : this.parts.find(x => x.melody)?.id
    return presetOn(p, this.state.tracks.map(t => t.id), this.mix, melody)
  }

  /** 现在听到的是曲子的第几秒：按倍数换算，减掉变速时的出声延迟 */
  time(): number {
    if (!this.state.playing) return this.offset
    const t = this.offset + Math.max(0, this.ctx.currentTime - this.startedAt - this.latency) * this.state.rate
    return Math.max(0, Math.min(t, this.state.duration))
  }

  /** 耳朵听到的是第几秒，每帧都在走：time() 再减掉出声延迟。画面跟这个走 */
  heard(): number {
    if (!this.state.playing) return this.offset
    // 报的延迟会跳，按真实时间慢慢靠过去，不让画面倒退
    const now = performance.now()
    const most = Math.min(now - this.lagAt, 50) * 0.0003
    this.lagAt = now
    this.outputLag += Math.max(-most, Math.min(most, (this.ctx.outputLatency || 0) - this.outputLag))
    const at = this.smooth.read(this.ctx.currentTime) - this.startedAt - this.latency - this.outputLag
    return Math.min(this.offset + Math.max(0, at) * this.state.rate, this.state.duration)
  }

  private synth(id: string, n: MidiNote, time: number) {
    const drum = this.drums.has(id)
    const kick = drum && n.pitch <= 36
    const length = drum ? (kick ? 0.18 : 0.09) : Math.max(0.06, n.duration)
    const env = this.ctx.createGain()
    env.connect(this.gain(id))
    env.gain.setValueAtTime(0, time)
    env.gain.linearRampToValueAtTime(n.velocity / 650, time + 0.004)
    env.gain.exponentialRampToValueAtTime(0.0001, time + length)
    let source: AudioScheduledSourceNode
    if (drum && !kick) {
      const noise = this.ctx.createBufferSource()
      noise.buffer = this.noiseBuffer()
      const filter = this.ctx.createBiquadFilter()
      filter.type = 'highpass'
      filter.frequency.value = n.pitch >= 42 ? 6500 : 700
      noise.connect(filter).connect(env)
      source = noise
    } else {
      const osc = this.ctx.createOscillator()
      osc.type = kick ? 'sine' : 'triangle'
      osc.frequency.setValueAtTime(kick ? 140 : 440 * 2 ** ((n.pitch - 69) / 12), time)
      if (kick) osc.frequency.exponentialRampToValueAtTime(45, time + 0.12)
      osc.connect(env)
      source = osc
    }
    source.start(time)
    source.stop(time + length)
    this.track(source)
  }

  private noiseBuffer(): AudioBuffer {
    if (!this.noise) {
      const sr = this.ctx.sampleRate
      this.noise = this.ctx.createBuffer(1, Math.ceil(0.2 * sr), sr)
      const samples = this.noise.getChannelData(0)
      for (let i = 0; i < samples.length; i++) samples[i] = Math.random() * 2 - 1
    }
    return this.noise
  }

  /** 记下排了的音源，响完自己拿掉 */
  private track(source: AudioScheduledSourceNode) {
    this.sources.add(source)
    source.onended = () => {
      this.sources.delete(source)
      source.disconnect()
    }
  }

  private gain(id: string): GainNode {
    let g = this.gains.get(id)
    if (!g) {
      g = this.ctx.createGain()
      g.connect(isMidi(id) || id === 'click' ? this.midiBus : this.audioBus)
      this.gains.set(id, g)
    }
    const t = this.state.tracks.find(x => x.id === id)
    g.gain.value = t && t.on ? t.volume : 0
    return g
  }

  /**
   * 同一声部的另一种来源：分轨 → 这个声部的 MIDI，MIDI → 这个声部的分轨（混音里用的那几轨优先，人声是主唱 + 和声）。
   * 原曲对应全部 MIDI；主音吉他的 MIDI 对应吉他分轨。另一边没有这个声部（比如鼓没有 MIDI）时返回空
   */
  counterparts(id: string): string[] {
    const ids = this.state.tracks.map(t => t.id)
    if (id === 'source') return ids.filter(x => isMidi(x) && x !== midiId('solo'))
    if (!isMidi(id)) return ids.includes(midiId(stemPart(id))) ? [midiId(stemPart(id))] : []
    const part = partOf(id) === 'solo' ? 'guitar' : partOf(id)
    const stems = ids.filter(x => !isMidi(x) && x !== 'click' && x !== 'source' && stemPart(x) === part)
    const mixed = stems.filter(x => this.mix.has(x))
    return mixed.length ? mixed : stems
  }

  /** 一组轨听的是哪种来源。另一边没有的声部（鼓）不算：MIDI 对照时鼓仍是分轨，也算在听 MIDI */
  sideOf(ids: string[]): Side {
    ids = ids.filter(id => id !== 'click')
    if (!ids.length) return null
    const both = ids.filter(id => this.counterparts(id).length)
    const judged = both.length ? both : ids
    const midi = judged.filter(isMidi).length
    return midi === 0 ? 'audio' : midi === judged.length ? 'midi' : 'mixed'
  }

  /** 开着的轨（不算节拍器） */
  onIds(): string[] {
    return this.state.tracks.filter(t => t.on && t.id !== 'click').map(t => t.id)
  }

  side(): Side {
    return this.sideOf(this.onIds())
  }

  /**
   * 一组轨里不是 to 这一边的换成同一声部的另一种来源，已经是的留着；
   * 另一边没有的声部原样留着（鼓没有 MIDI，对照时仍然听得到节奏）
   */
  toSide(ids: string[], to: 'audio' | 'midi'): string[] {
    const out = new Set<string>()
    for (const id of ids) {
      const other = isMidi(id) === (to === 'midi') ? [] : this.counterparts(id)
      for (const x of other.length ? other : [id]) out.add(x)
    }
    return [...out]
  }

  /** 只开这些轨（节拍器不动） */
  setOn(ids: Iterable<string>) {
    const on = new Set(ids)
    for (const t of this.state.tracks) if (t.id !== 'click') t.on = on.has(t.id)
    this.applyMix()
  }

  applyMix() {
    for (const t of this.state.tracks) this.gain(t.id)
  }

  applyPreset(p: Preset) {
    this.setOn(this.presetTracks(p))
  }

  currentPreset(): Preset | null {
    const on = this.onIds().sort().join()
    const ids = this.state.tracks.map(t => t.id)
    for (const k of Object.keys(PRESETS) as Preset[]) if (this.presetTracks(k).filter(id => ids.includes(id)).sort().join() === on) return k
    return null
  }

  /** 变调节点第一次用到时才建（要加载 WASM） */
  private loadStretch(): Promise<StretchNode> {
    this.stretchLoading ??= SignalsmithStretch(this.ctx, { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [2] }).then(async node => {
      const latency = await node.latency()
      this.stretchLatency = Number.isFinite(latency) ? Math.min(Math.max(latency, 0), 2) : 0
      node.connect(this.ctx.destination)
      this.stretch = node
      return node
    })
    return this.stretchLoading
  }

  /** 原速：两条总线直连。变速：音频总线过变调节点，MIDI 总线过等长的延迟 */
  private route() {
    this.audioBus.disconnect()
    this.midiBus.disconnect()
    const r = this.state.rate
    if (r === 1 || !this.stretch) {
      this.latency = 0
      this.audioBus.connect(this.ctx.destination)
      this.midiBus.connect(this.ctx.destination)
      void this.stretch?.stop()
      return
    }
    this.latency = this.stretchLatency
    this.delay.delayTime.value = this.latency
    void this.stretch.schedule({ active: true, semitones: -12 * Math.log2(r) })
    this.audioBus.connect(this.stretch)
    this.midiBus.connect(this.delay)
  }

  /** 变速时先把变调节点建好、接上；原速什么都不用等 */
  private async ready() {
    if (this.state.rate !== 1 && !this.stretch) {
      await this.loadStretch()
      this.route()
    }
  }

  /** 换播放倍数：播放中从当前位置按新速度接着放 */
  async setRate(r: number) {
    if (r === this.state.rate) return
    if (r !== 1) await this.loadStretch()
    const wasPlaying = this.state.playing
    const t = this.time()
    if (wasPlaying) this.halt()
    this.state.rate = r
    localStorage.setItem('bapu.rate', String(r))
    this.offset = t
    this.route()
    if (wasPlaying) this.play()
  }

  async play() {
    if (this.state.playing) return
    await this.ready()
    if (this.state.playing) return
    this.ctx.resume()
    const r = this.state.rate
    const when = this.ctx.currentTime + 0.05
    const from = this.offset >= this.state.duration - 0.05 ? 0 : this.offset
    for (const [id, buf] of this.buffers) {
      const src = this.ctx.createBufferSource()
      src.buffer = buf
      src.playbackRate.value = r
      src.connect(this.gain(id))
      src.start(when, from)
      this.sources.add(src)
    }
    this.startedAt = when
    this.offset = from
    for (const [id, notes] of this.midi) this.cursors.set(id, lowerBound(notes, from, n => n.time))
    this.clickCursor = lowerBound(this.analysis?.grid.beats ?? [], from, t => t)
    this.state.playing = true
    this.pump()
    this.timer = window.setInterval(() => this.pump(), TICK_MS)
  }

  /** 把 [现在, 现在 + LOOKAHEAD) 内要响的 MIDI 音和节拍器交给音频线程。时间都是曲子里的秒数，按倍数换成 AudioContext 的时间 */
  private pump() {
    const r = this.state.rate
    const ahead = document.hidden ? LOOKAHEAD_HIDDEN : LOOKAHEAD
    const horizon = this.offset + (this.ctx.currentTime - this.startedAt + ahead) * r
    const toCtx = (t: number) => this.startedAt + (t - this.offset) / r
    for (const [id, notes] of this.midi) {
      const inst = this.insts.get(id)
      let i = this.cursors.get(id) ?? 0
      while (i < notes.length && notes[i].time < horizon) {
        const n = notes[i]
        if (this.drums.has(id) || !inst || !this.instReady.has(id)) {
          this.synth(id, { ...n, duration: n.duration / r }, toCtx(n.time))
        } else inst.start({ note: n.pitch, velocity: n.velocity, time: toCtx(n.time), duration: Math.max(0.05, n.duration / r) })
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
      osc.frequency.value = this.downbeats.has(idx) ? 1760 : 1100
      const env = this.ctx.createGain()
      env.gain.setValueAtTime(0.5, start)
      env.gain.exponentialRampToValueAtTime(0.001, start + 0.05)
      osc.connect(env).connect(out)
      osc.start(start)
      osc.stop(start + 0.06)
      this.track(osc)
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
    if (this.state.playing) this.pause()
    else this.play()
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
    this.sources.clear()
    for (const inst of this.insts.values()) inst.stop()
    this.state.playing = false
  }
}

/** 按时间排好的一串里第一个不早于 t 的下标 */
function lowerBound<T>(items: T[], t: number, time: (x: T) => number): number {
  let lo = 0
  let hi = items.length
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (time(items[mid]) < t) lo = mid + 1
    else hi = mid
  }
  return lo
}

export const engine = new Engine()

if (import.meta.env.DEV) (window as unknown as { __engine: Engine }).__engine = engine
