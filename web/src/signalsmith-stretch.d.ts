// signalsmith-stretch 没带类型声明，这里只写用到的部分（见它的 README）
declare module 'signalsmith-stretch' {
  export interface StretchNode extends AudioWorkletNode {
    // 方法都是发给音频线程的，返回 Promise
    schedule(change: { output?: number; active?: boolean; semitones?: number; rate?: number; tonalityHz?: number }): Promise<unknown>
    start(when?: number): Promise<unknown>
    stop(when?: number): Promise<unknown>
    /** 处理实时输入时的延迟（秒） */
    latency(): Promise<number>
  }
  export default function SignalsmithStretch(ctx: BaseAudioContext, options?: AudioWorkletNodeOptions): Promise<StretchNode>
}
