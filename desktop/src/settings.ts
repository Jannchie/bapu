import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'

export interface Settings {
  /** 曲库文件夹；没选过就用默认的 */
  library?: string
  bounds?: { x: number; y: number; width: number; height: number }
  maximized?: boolean
  /** 上次的配色，下次开窗时先用上，不闪一下白 */
  colors?: { symbol: string; background: string }
}

/** 没有或坏了都当没设过 */
export function readSettings(file: string): Settings {
  try {
    return JSON.parse(readFileSync(file, 'utf8')) ?? {}
  } catch {
    return {}
  }
}

export function writeSettings(file: string, settings: Settings) {
  mkdirSync(dirname(file), { recursive: true })
  writeFileSync(file, JSON.stringify(settings, null, 1))
}
