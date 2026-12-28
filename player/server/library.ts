import { createHash } from 'node:crypto'
import { mkdir, readdir, readFile, rename, stat, writeFile } from 'node:fs/promises'
import { basename, extname, join, resolve } from 'node:path'
import type { BarWarning, ScoreAudio } from '../src/song.ts'

/**
 * 曲库：一个文件夹，每首歌一个子文件夹，名字是 id，里面的 song.json 写着曲名、谱和录音在哪。
 * 路径相对子文件夹，也可以是绝对路径（文件留在原处）。扒谱工具按同样的格式往里放（src/bapu/publish.py）。
 */
export interface Song {
  title: string
  /** 放在哪个文件夹里，用 / 分层；空的在最上面 */
  collection: string
  /** 什么时候加的（毫秒），最近的排在前面 */
  added: number
  /** 谱：Guitar Pro 或 alphaTex 文件 */
  score: string
  warnings: BarWarning[]
  audio: (ScoreAudio & { file: string })[]
  /** 在播放器里删掉了。留着这一条，扒谱工具才不会又放回来 */
  removed?: boolean
}

export interface SongItem {
  id: string
  title: string
  collection: string
}

/** 要告诉用户的错误 */
export class LibraryError extends Error {
  readonly status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export const SCORE_SUFFIXES = ['.gp', '.gp3', '.gp4', '.gp5', '.gpx', '.alphatex', '.atex']

export class Library {
  readonly root: string
  /** 几百首的 song.json 每次全读一遍太慢，文件没变就用上次读的 */
  private known = new Map<string, { time: number; song: Song }>()

  constructor(root: string) {
    this.root = resolve(root)
  }

  private dir(id: string) {
    if (!/^[\w-]+$/.test(id)) throw new LibraryError(404, '曲库里没有这首')
    return join(this.root, id)
  }

  private async read(id: string): Promise<Song | null> {
    const file = join(this.dir(id), 'song.json')
    try {
      const time = (await stat(file)).mtimeMs
      const known = this.known.get(id)
      if (known?.time === time) return known.song
      const song = { collection: '', added: 0, warnings: [], audio: [], ...JSON.parse(await readFile(file, 'utf8')) } as Song
      this.known.set(id, { time, song })
      return song
    } catch (e) {
      if ((e as NodeJS.ErrnoException).code === 'ENOENT') return null
      throw e
    }
  }

  async song(id: string): Promise<Song> {
    const song = await this.read(id)
    if (!song || song.removed) throw new LibraryError(404, '曲库里没有这首')
    return song
  }

  async list(): Promise<SongItem[]> {
    const names = await readdir(this.root).catch(() => [])
    // 有一首坏了不影响别的
    const songs = await Promise.all(names.map(async id => ({ id, song: await this.read(id).catch(() => null) })))
    return songs
      .flatMap(({ id, song }) => (song && !song.removed ? [{ id, song }] : []))
      .sort((a, b) => b.song.added - a.song.added)
      .map(({ id, song: { title, collection } }) => ({ id, title, collection }))
  }

  async scoreFile(id: string): Promise<string> {
    return this.existing(resolve(this.dir(id), (await this.song(id)).score), '找不到谱文件')
  }

  async audioFile(id: string, audio: string): Promise<string> {
    const found = (await this.song(id)).audio.find(a => a.id === audio)
    if (!found) throw new LibraryError(404, '没有这条录音')
    return this.existing(resolve(this.dir(id), found.file), '找不到录音文件')
  }

  private async existing(path: string, message: string) {
    if (!(await stat(path).catch(() => null))?.isFile()) throw new LibraryError(404, `${message}：${path}`)
    return path
  }

  /** 加一份谱，拷进曲库。同一份文件加两次是同一首 */
  async add(name: string, data: Uint8Array): Promise<string> {
    const file = basename(name.replaceAll('\\', '/'))
    const suffix = extname(file).toLowerCase()
    if (suffix === '.pdf') throw new LibraryError(422, '播放器不能直接读 PDF，先用扒谱工具转换')
    if (!SCORE_SUFFIXES.includes(suffix)) throw new LibraryError(422, `不支持 ${suffix || '没有扩展名的'} 文件`)
    if (!data.length) throw new LibraryError(422, '文件是空的')
    const id = createHash('sha1').update(data).digest('hex').slice(0, 12)
    const known = await this.read(id)
    if (known && !known.removed) return id
    const dir = this.dir(id)
    await mkdir(dir, { recursive: true })
    await writeFile(join(dir, `score${suffix}`), data)
    await this.write(id, { title: basename(file, extname(file)), collection: '', added: Date.now(), score: `score${suffix}`, warnings: [], audio: [] })
    return id
  }

  /** 从曲库里拿掉。谱和录音文件都不删 */
  async remove(id: string) {
    await this.write(id, { ...(await this.song(id)), removed: true })
  }

  private async write(id: string, song: Song) {
    const file = join(this.dir(id), 'song.json')
    await writeFile(`${file}.tmp`, `${JSON.stringify(song, null, 1)}\n`)
    await rename(`${file}.tmp`, file)
    this.known.delete(id)
  }
}
