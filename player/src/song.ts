/** 播放器和谱从哪来之间的约定。曲库文件的格式见 player/server/library.ts */

/** 转换时没通过核对的小节 */
export type BarWarning = { bar: number; text: string }

/** 能跟着谱放的录音。谱和它怎么对上，两种写法 */
export interface ScoreAudio {
  id: string
  label: string
  /** 谱上第 t 秒在录音的 offset + t × scale 秒；没有 offset 也没有 beats 是没对齐 */
  offset?: number | null
  scale?: number
  /** 录音的速度有快有慢时：按演奏顺序每个小节各拍的起点（秒），每小节最后多一个终点 */
  beats?: number[][]
}

/** 曲库列表里的一首 */
export interface SongItem {
  id: string
  title: string
  /** 放在哪个文件夹里，用 / 分层；空的在最上面 */
  collection: string
}

/** 播放器能直接读的谱 */
export const SCORE_SUFFIXES = ['.gp', '.gp3', '.gp4', '.gp5', '.gpx', '.alphatex', '.atex']

/** 一份打开的谱：Guitar Pro 或 alphaTex 文件的内容 */
export interface OpenScore {
  id: string
  name: string
  bytes: Uint8Array
  warnings: BarWarning[]
  audio: ScoreAudio[]
}
