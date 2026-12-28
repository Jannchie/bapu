import { createReadStream } from 'node:fs'
import { stat } from 'node:fs/promises'
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http'
import { extname, join, resolve, sep } from 'node:path'
import { pipeline } from 'node:stream/promises'
import { type Library, LibraryError } from './library.ts'

const TYPES: Record<string, string> = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.json': 'application/json',
  '.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.wav': 'audio/wav', '.flac': 'audio/flac', '.ogg': 'audio/ogg',
}
const MAX_SCORE = 50 * 1024 * 1024
const LOCAL = new Set(['localhost', '127.0.0.1', '[::1]'])

async function body(req: IncomingMessage): Promise<Buffer> {
  const parts: Buffer[] = []
  let size = 0
  for await (const part of req) {
    size += part.length
    if (size > MAX_SCORE) throw new LibraryError(413, '文件太大')
    parts.push(part)
  }
  return Buffer.concat(parts)
}

function json(res: ServerResponse, data: unknown, status = 200) {
  res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' }).end(JSON.stringify(data))
}

async function file(req: IncomingMessage, res: ServerResponse, path: string, cache: string) {
  const { size } = await stat(path)
  res.writeHead(200, {
    'Content-Type': TYPES[extname(path).toLowerCase()] ?? 'application/octet-stream', 'Content-Length': size, 'Cache-Control': cache,
  })
  if (req.method === 'HEAD') return void res.end()
  // 听到一半关掉页面不算错
  await pipeline(createReadStream(path), res).catch(() => res.destroy())
}

/** 播放器的本地服务：曲库的接口，和构建好的页面（web） */
export function createApp(library: Library, web: string): Server {
  const root = resolve(web)

  async function api(req: IncomingMessage, res: ServerResponse, url: URL) {
    const [kind, id, part, sub] = url.pathname.split('/').slice(2).map(decodeURIComponent)
    const route = `${req.method} ${kind}${id ? '/:id' : ''}${part ? `/${part}` : ''}${sub ? '/:sub' : ''}`
    switch (route) {
      case 'GET songs':
        return json(res, await library.list())
      case 'POST songs':
        return json(res, { id: await library.add(url.searchParams.get('name') ?? '', await body(req)) })
      case 'GET songs/:id': {
        const { title, warnings, audio } = await library.song(id)
        return json(res, { id, title, warnings, audio: audio.map(({ file: _, ...a }) => a) })
      }
      case 'DELETE songs/:id':
        await library.remove(id)
        return json(res, { ok: true })
      case 'GET songs/:id/score':
        return file(req, res, await library.scoreFile(id), 'no-cache')
      case 'GET songs/:id/audio/:sub':
        return file(req, res, await library.audioFile(id, sub), 'no-cache')
    }
    throw new LibraryError(404, '没有这个接口')
  }

  async function page(req: IncomingMessage, res: ServerResponse, url: URL) {
    const path = join(root, url.pathname === '/' ? 'index.html' : decodeURIComponent(url.pathname))
    const found = path.startsWith(root + sep) && (await stat(path).catch(() => null))?.isFile()
    if (!found) throw new LibraryError(404, url.pathname === '/' ? '页面还没构建，先运行 pnpm build' : '没有这个文件')
    // assets/ 里的文件名带哈希，长期缓存；其余每次都重新验证，不然旧页面会一直引用旧的 js
    return file(req, res, path, url.pathname.startsWith('/assets/') ? 'public, max-age=31536000, immutable' : 'no-cache')
  }

  return createServer(async (req, res) => {
    try {
      const url = new URL(req.url ?? '/', 'http://localhost')
      // 只给本机的页面用：别的网站不能借浏览器来读曲库、删歌
      const host = new URL(`http://${req.headers.host}`)
      const origin = req.headers.origin
      if (!LOCAL.has(host.hostname) || (origin && !LOCAL.has(new URL(origin).hostname))) throw new LibraryError(403, '只能在本机使用')
      if (url.pathname.startsWith('/api/')) await api(req, res, url)
      else await page(req, res, url)
    } catch (e) {
      const known = e instanceof LibraryError
      const bad = e instanceof URIError || (e as NodeJS.ErrnoException).code === 'ERR_INVALID_URL'
      if (!known && !bad) console.error(e)
      if (res.headersSent) res.destroy()
      else json(res, { detail: known ? e.message : bad ? '地址不对' : '服务出错了' }, known ? e.status : bad ? 400 : 500)
    }
  })
}
