import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { request } from 'node:http'
import type { AddressInfo } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { after, before, test } from 'node:test'
import { createApp } from './app.ts'
import { Library } from './library.ts'

const root = mkdtempSync(join(tmpdir(), 'player-'))
const outside = join(root, 'elsewhere')
const server = createApp(new Library(join(root, 'library')), join(root, 'web'))
let base = ''
const get = (path: string, init?: RequestInit) => fetch(base + path, init)
// 测试里直接按约定取字段
const read = async (res: Response) => (await res.json()) as any
const add = (name: string, data: string) => get(`/api/songs?name=${encodeURIComponent(name)}`, { method: 'POST', body: data })

before(async () => {
  for (const d of [outside, join(root, 'library/abc'), join(root, 'web')]) mkdirSync(d, { recursive: true })
  writeFileSync(join(outside, 'demo.mp3'), 'mp3')
  writeFileSync(join(root, 'web/index.html'), 'page')
  writeFileSync(join(root, 'secret.txt'), 'secret')
  writeFileSync(join(root, 'library/abc/score.alphatex'), '1.1')
  writeFileSync(join(root, 'library/abc/song.json'), JSON.stringify({
    title: 'a', collection: '套', added: 1, score: 'score.alphatex', warnings: [{ bar: 2, text: 'x' }],
    audio: [{ id: 'demo', label: '示范', file: join(outside, 'demo.mp3'), offset: 1.5, scale: 1 }],
  }))
  mkdirSync(join(root, 'library/broken'))
  writeFileSync(join(root, 'library/broken/song.json'), '{')
  await new Promise<void>(done => server.listen(0, '127.0.0.1', done))
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`
})
after(() => server.close())

test('列曲库、取谱和录音，坏的一首不影响别的', async () => {
  assert.deepEqual(await read(await get('/api/songs')), [{ id: 'abc', title: 'a', collection: '套' }])
  assert.deepEqual(await read(await get('/api/songs/abc')), {
    id: 'abc', title: 'a', warnings: [{ bar: 2, text: 'x' }], audio: [{ id: 'demo', label: '示范', offset: 1.5, scale: 1 }],
  })
  assert.equal(await (await get('/api/songs/abc/score')).text(), '1.1')
  assert.equal(await (await get('/api/songs/abc/audio/demo')).text(), 'mp3')
  assert.equal((await get('/api/songs/abc/audio/nope')).status, 404)
})

test('加谱、删谱，删了不丢文件，再加能回来', async () => {
  const { id } = await read(await add('我的谱.gp', 'gp'))
  assert.equal((await read(await get('/api/songs')))[0].title, '我的谱')
  assert.equal((await get(`/api/songs/${id}`, { method: 'DELETE' })).status, 200)
  assert.equal((await get(`/api/songs/${id}`)).status, 404)
  assert.ok(existsSync(join(root, 'library', id, 'score.gp')))
  assert.equal((await read(await add('我的谱.gp', 'gp'))).id, id)
  assert.equal((await get(`/api/songs/${id}`)).status, 200)
})

test('读不了的不收', async () => {
  for (const [name, data] of [['a.pdf', 'x'], ['a.exe', 'x'], ['a.gp', '']]) assert.equal((await add(name, data)).status, 422)
})

test('读不到曲库和页面以外的文件', async () => {
  assert.equal(await (await get('/')).text(), 'page')
  for (const path of ['/..%2fsecret.txt', '/..%5csecret.txt', '/api/songs/..%2f..', '/api/songs/..%5c../score']) assert.equal((await get(path)).status, 404, path)
})

test('别的网站用不了', async () => {
  assert.equal((await get('/api/songs/abc', { method: 'DELETE', headers: { Origin: 'https://example.com' } })).status, 403)
  const status = await new Promise(done => request(`${base}/api/songs`, { headers: { Host: 'example.com' } }, r => done(r.resume().statusCode)).end())
  assert.equal(status, 403)
})
