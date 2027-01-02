import * as alphaTab from '@coderline/alphatab'
import soundFontUrl from '@coderline/alphatab/soundfont/sonivox.sf3?url'

/**
 * 对比用的音频：左声道是合成器弹的谱，右声道是录音。
 * 合成的部分按录音的时间离线渲染，两边写进一条音频，变速、跳转都不会错开。
 */

const RATE = 44100
let soundFont: Promise<Uint8Array> | undefined

/** 只用来导出的合成器，不出声，输出全是空的 */
function silentSynth() {
  const none = { on: () => () => {}, off: () => {}, trigger: () => {} }
  const nothing = () => {}
  const output: alphaTab.synth.ISynthOutput = {
    sampleRate: RATE, ready: none, samplesPlayed: none, sampleRequest: none,
    open: nothing, play: nothing, pause: nothing, destroy: nothing, addSamples: nothing, resetSamples: nothing, activate: nothing,
    enumerateOutputDevices: async () => [], setOutputDevice: async () => {}, getOutputDevice: async () => null,
  }
  return new alphaTab.synth.AlphaSynth(output, 0)
}

export interface SplitOptions {
  recording: Uint8Array
  /** 各轨音量，不出声是 0 */
  volumes: number[]
  /** 谱上第几 tick 在录音的第几秒 */
  timeOf: (tick: number) => number
  /** 生成 MIDI 时套在外面，临时改谱用 */
  around: (generate: () => void) => void
  cancelled: () => boolean
}

/**
 * 谱的 MIDI，每个事件挪到录音里的时间上，速度固定 120。
 * alphaTab 导出时也能套同步点，但它是边放边调速，误差会攒起来，渐慢的地方能差 0.2 秒
 */
function midiAt(api: alphaTab.AlphaTabApi, score: alphaTab.model.Score, { timeOf, around }: SplitOptions) {
  const { MidiFile, MidiEventType, TempoChangeEvent } = alphaTab.midi
  const source = new MidiFile()
  const generator = new alphaTab.midi.MidiFileGenerator(score, api.settings, new alphaTab.midi.AlphaSynthMidiFileHandler(source))
  generator.applyTranspositionPitches = false
  around(() => generator.generate())
  const midi = new MidiFile()
  midi.addEvent(new TempoChangeEvent(0, 500_000))
  const ticksPerSecond = midi.division * 2
  for (const e of source.events) {
    if (e.type === MidiEventType.TempoChange) continue
    const time = timeOf(e.tick)
    // 片段示范从曲子中间开始录，之前的音不要；音色、音量这些设置留着
    if (time < 0 && e.type === MidiEventType.NoteOn) continue
    e.tick = Math.max(0, time) * ticksPerSecond
    midi.addEvent(e)
  }
  return { midi, pitches: generator.transpositionPitches }
}

/** 合成器弹的谱，单声道，第 0 个采样就是录音的开头 */
async function synthesize(api: alphaTab.AlphaTabApi, score: alphaTab.model.Score, options: SplitOptions) {
  const { volumes, cancelled } = options
  const { midi, pitches } = midiAt(api, score, options)
  soundFont ??= fetch(soundFontUrl).then(async r => new Uint8Array(await r.arrayBuffer()))
  const settings = new alphaTab.synth.AudioExportOptions()
  settings.sampleRate = RATE
  settings.useSyncPoints = false
  settings.soundFonts = [await soundFont]
  // 这一层的音量按 MIDI 通道给。有的轨共用通道，取响的
  for (const [i, { playbackInfo }] of score.tracks.entries()) {
    for (const channel of [playbackInfo.primaryChannel, playbackInfo.secondaryChannel]) {
      settings.trackVolume.set(channel, Math.max(volumes[i], settings.trackVolume.get(channel) ?? 0))
    }
  }
  // api.exportAudio 会另建一个播放器，还让正在放的那个重新装音色，声音就断了，所以直接用合成器
  const exporter = silentSynth().exportAudio(settings, midi, [], pitches)
  const chunks: Float32Array[] = []
  for (let chunk = exporter.render(500); chunk && !cancelled(); chunk = exporter.render(500)) {
    const mono = new Float32Array(chunk.samples.length / 2)
    for (let i = 0; i < mono.length; i++) mono[i] = (chunk.samples[2 * i] + chunk.samples[2 * i + 1]) / 2
    chunks.push(mono)
    // 在主线程上算，一段一段来，界面不卡
    await new Promise(resolve => setTimeout(resolve))
  }
  const out = new Float32Array(chunks.reduce((n, c) => n + c.length, 0))
  let at = 0
  for (const c of chunks) {
    out.set(c, at)
    at += c.length
  }
  return out
}

async function decode(bytes: Uint8Array) {
  const buffer = await new OfflineAudioContext(1, 1, RATE).decodeAudioData(bytes.slice().buffer)
  const out = new Float32Array(buffer.length)
  for (let c = 0; c < buffer.numberOfChannels; c++) {
    const data = buffer.getChannelData(c)
    for (let i = 0; i < out.length; i++) out[i] += data[i] / buffer.numberOfChannels
  }
  return out
}

/** 有声部分的响度，和峰值 */
function level(samples: Float32Array) {
  let sum = 0
  let count = 0
  let peak = 0
  for (const x of samples) {
    const a = Math.abs(x)
    if (a > peak) peak = a
    if (a > 0.001) {
      sum += x * x
      count++
    }
  }
  return { rms: Math.sqrt(sum / (count || 1)), peak }
}

/** 16 位双声道 WAV */
function wav(left: Float32Array, right: Float32Array, leftGain: number) {
  const frames = Math.max(left.length, right.length)
  const bytes = new Uint8Array(44 + frames * 4)
  const view = new DataView(bytes.buffer)
  const text = (at: number, s: string) => [...s].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)))
  text(0, 'RIFF')
  view.setUint32(4, 36 + frames * 4, true)
  text(8, 'WAVEfmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 2, true)
  view.setUint32(24, RATE, true)
  view.setUint32(28, RATE * 4, true)
  view.setUint16(32, 4, true)
  view.setUint16(34, 16, true)
  text(36, 'data')
  view.setUint32(40, frames * 4, true)
  const pcm = new Int16Array(bytes.buffer, 44)
  const sample = (x = 0) => Math.max(-1, Math.min(1, x)) * 32767
  for (let i = 0; i < frames; i++) {
    pcm[2 * i] = sample(left[i] * leftGain || 0)
    pcm[2 * i + 1] = sample(right[i])
  }
  return bytes
}

/** 左合成、右录音。中途不要了（cancelled）就返回 null */
export async function splitAudio(api: alphaTab.AlphaTabApi, score: alphaTab.model.Score, options: SplitOptions) {
  const right = await decode(options.recording)
  const left = await synthesize(api, score, options)
  if (options.cancelled()) return null
  // 两边调到差不多响
  const a = level(left)
  const b = level(right)
  return wav(left, right, a.peak ? Math.min(b.rms / a.rms, 1 / a.peak) : 0)
}
