import type { OpenScore } from './song'

export interface Song {
  id: string
  title: string
  collection: string
}

async function ok(res: Response): Promise<Response> {
  if (res.ok) return res
  const detail = await res.json().then(j => j.detail, () => null)
  throw new Error(detail ?? res.statusText)
}
const json = async <T>(url: string, init?: RequestInit): Promise<T> => (await ok(await fetch(url, init))).json()
const bytes = async (url: string) => new Uint8Array(await (await ok(await fetch(url))).arrayBuffer())

/** 本地服务的接口，见 server/app.ts */
export const api = {
  songs: () => json<Song[]>('/api/songs'),
  async open(id: string): Promise<OpenScore> {
    const [{ title, ...info }, data] = await Promise.all([
      json<Omit<OpenScore, 'name' | 'bytes'> & { title: string }>(`/api/songs/${id}`),
      bytes(`/api/songs/${id}/score`),
    ])
    return { ...info, name: title, bytes: data }
  },
  audio: (id: string, audio: string) => bytes(`/api/songs/${id}/audio/${encodeURIComponent(audio)}`),
  add: (file: File) => json<{ id: string }>(`/api/songs?name=${encodeURIComponent(file.name)}`, { method: 'POST', body: file }),
  remove: (id: string) => json(`/api/songs/${id}`, { method: 'DELETE' }),
}
