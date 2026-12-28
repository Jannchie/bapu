/** 播放器和谱从哪来之间的约定。曲库文件的格式见 player/server/library.ts */

/** 转换时没通过核对的小节 */
export type BarWarning = { bar: number; text: string }

/** 能跟着谱放的录音。谱和它怎么对上，两种写法 */
export interface ScoreAudio {
  id: string
  label: string
  /** 谱上第 t 秒在录音的 offset + t × scale 秒；null 是没对齐 */
  offset: number | null
  scale: number
  /** 录音的速度有快有慢时：按演奏顺序每个小节各拍的起点（秒），每小节最后多一个终点。有它就不看 offset、scale */
  beats?: number[][]
}

/** 一份打开的谱：Guitar Pro 或 alphaTex 文件的内容 */
export interface OpenScore {
  id: string
  name: string
  bytes: Uint8Array
  warnings: BarWarning[]
  audio: ScoreAudio[]
}
