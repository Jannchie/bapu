import { bytes, json } from './http'
import type { OpenScore, SongItem } from './song'

/** 本地服务的接口，见 server/app.ts */
export const api = {
  songs: () => fetch('/api/songs').then(r => json<SongItem[]>(r)),
  async open(id: string): Promise<OpenScore> {
    const [{ title, ...info }, data] = await Promise.all([
      fetch(`/api/songs/${id}`).then(r => json<Omit<OpenScore, 'name' | 'bytes'> & { title: string }>(r)),
      bytes(`/api/songs/${id}/score`),
    ])
    return { ...info, name: title, bytes: data }
  },
  audio: (id: string, audio: string) => bytes(`/api/songs/${id}/audio/${encodeURIComponent(audio)}`),
  add: (file: File) => fetch(`/api/songs?name=${encodeURIComponent(file.name)}`, { method: 'POST', body: file }).then(r => json<{ id: string }>(r)),
  remove: (id: string) => fetch(`/api/songs/${id}`, { method: 'DELETE' }).then(r => json(r)),
}
