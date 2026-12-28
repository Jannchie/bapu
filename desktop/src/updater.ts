import { app } from 'electron'
import updater from 'electron-updater'
import type { Update } from '../../player/src/desktop.ts'

const { autoUpdater } = updater
const EVERY = 6 * 60 * 60 * 1000

/**
 * 从 GitHub Releases 更新：打开后和之后每 6 小时查一次，在后台下载。
 * 下好了只提示，不打断练习；点了提示马上装，不点就在退出时装。
 */
export class Updater {
  current: Update = { state: app.isPackaged ? 'idle' : 'off' }
  private readonly notify: (update: Update) => void
  private version = ''

  constructor(notify: (update: Update) => void) {
    this.notify = notify
    if (!app.isPackaged) return
    autoUpdater.on('update-available', ({ version }) => {
      this.version = version
      this.set({ state: 'downloading', version, percent: 0 })
    })
    autoUpdater.on('update-not-available', () => this.set({ state: 'latest' }))
    autoUpdater.on('download-progress', ({ percent }) => this.set({ state: 'downloading', version: this.version, percent }))
    autoUpdater.on('update-downloaded', ({ version }) => this.set({ state: 'ready', version }))
    autoUpdater.on('error', e => this.set({ state: 'error', message: e.message.split('\n')[0] }))
    this.check()
    setInterval(() => this.check(), EVERY)
  }

  private set(update: Update) {
    this.current = update
    this.notify(update)
  }

  async check() {
    if (['off', 'checking', 'downloading', 'ready'].includes(this.current.state)) return
    this.set({ state: 'checking' })
    // 出错走上面的 error 事件
    await autoUpdater.checkForUpdates().catch(() => {})
  }

  install() {
    // 安静地装，装完重新打开
    if (this.current.state === 'ready') autoUpdater.quitAndInstall(true, true)
  }
}
