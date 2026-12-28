import { createReadStream } from 'node:fs'
import { stat } from 'node:fs/promises'
import { createServer, type Server } from 'node:http'
import { extname, join, resolve, sep } from 'node:path'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import type { ReadableStream } from 'node:stream/web'
import { type Library, LibraryError } from './library.ts'

const TYPES: Record<string, string> = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.json': 'application/json',
  '.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.wav': 'audio/wav', '.flac': 'audio/flac', '.ogg': 'audio/ogg',
}
const MAX_SCORE = 50 * 1024 * 1024
const LOCAL = new Set(['localhost', '127.0.0.1', '[::1]'])

async function body(req: Request): Promise<Buffer> {
  const parts: Uint8Array[] = []
  let size = 0
  for await (const part of (req.body ?? []) as AsyncIterable<Uint8Array>) {
    size += part.length
    if (size > MAX_SCORE) throw new LibraryError(413, '文件太大')
    parts.push(part)
  }
  return Buffer.concat(parts)
}

const json = (data: unknown, status = 200) => Response.json(data, { status, headers: { 'Cache-Control': 'no-store' } })

async function file(req: Request, path: string, cache: string): Promise<Response> {
  const { size } = await stat(path)
  const headers = {
    'Content-Type': TYPES[extname(path).toLowerCase()] ?? 'application/octet-stream', 'Content-Length': `${size}`, 'Cache-Control': cache,
  }
  return new Response(req.method === 'HEAD' ? null : Readable.toWeb(createReadStream(path)), { headers })
}

function failure(e: unknown): Response {
  if (e instanceof LibraryError) return json({ detail: e.message }, e.status)
  if (e instanceof URIError || (e as NodeJS.ErrnoException).code === 'ERR_INVALID_URL') return json({ detail: '地址不对' }, 400)
  console.error(e)
  return json({ detail: '服务出错了' }, 500)
}

export type Handler = (req: Request) => Promise<Response>

/** 曲库的接口，和构建好的页面（web）。不管请求从哪来：本地服务和桌面应用共用 */
export function createHandler(library: Library, web: string): Handler {
  const root = resolve(web)

  async function api(req: Request, url: URL) {
    const [kind, id, part, sub] = url.pathname.split('/').slice(2).map(decodeURIComponent)
    const route = `${req.method} ${kind}${id ? '/:id' : ''}${part ? `/${part}` : ''}${sub ? '/:sub' : ''}`
    switch (route) {
      case 'GET songs':
        return json(await library.list())
      case 'POST songs':
        return json({ id: await library.add(url.searchParams.get('name') ?? '', await body(req)) })
      case 'GET songs/:id': {
        const { title, warnings, audio } = await library.song(id)
        return json({ id, title, warnings, audio: audio.map(({ file: _, ...a }) => a) })
      }
      case 'DELETE songs/:id':
        await library.remove(id)
        return json({ ok: true })
      case 'GET songs/:id/score':
        return file(req, await library.scoreFile(id), 'no-cache')
      case 'GET songs/:id/audio/:sub':
        return file(req, await library.audioFile(id, sub), 'no-cache')
    }
    throw new LibraryError(404, '没有这个接口')
  }

  async function page(req: Request, url: URL) {
    const path = join(root, url.pathname === '/' ? 'index.html' : decodeURIComponent(url.pathname))
    const found = path.startsWith(root + sep) && (await stat(path).catch(() => null))?.isFile()
    if (!found) throw new LibraryError(404, url.pathname === '/' ? '页面还没构建，先运行 pnpm build' : '没有这个文件')
    // assets/ 里的文件名带哈希，长期缓存；其余每次都重新验证，不然旧页面会一直引用旧的 js
    return file(req, path, url.pathname.startsWith('/assets/') ? 'public, max-age=31536000, immutable' : 'no-cache')
  }

  return async (req) => {
    try {
      const url = new URL(req.url)
      return await (url.pathname.startsWith('/api/') ? api(req, url) : page(req, url))
    } catch (e) {
      return failure(e)
    }
  }
}

/** 播放器的本地服务 */
export function createApp(library: Library, web: string): Server {
  const handle = createHandler(library, web)

  return createServer(async (req, res) => {
    let answer: Response
    try {
      // 只给本机的页面用：别的网站不能借浏览器来读曲库、删歌
      const host = new URL(`http://${req.headers.host}`)
      const origin = req.headers.origin
      if (!LOCAL.has(host.hostname) || (origin && !LOCAL.has(new URL(origin).hostname))) throw new LibraryError(403, '只能在本机使用')
      const method = req.method ?? 'GET'
      const body = method === 'GET' || method === 'HEAD' ? null : Readable.toWeb(req)
      answer = await handle(new Request(new URL(req.url ?? '/', 'http://localhost'), { method, body, duplex: 'half' }))
    } catch (e) {
      answer = failure(e)
    }
    res.writeHead(answer.status, Object.fromEntries(answer.headers))
    if (!answer.body) return void res.end()
    // 听到一半关掉页面不算错
    await pipeline(Readable.fromWeb(answer.body as ReadableStream), res).catch(() => res.destroy())
  })
}
