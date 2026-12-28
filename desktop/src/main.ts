import { mkdir, readFile, stat } from 'node:fs/promises'
import { basename, extname, join, resolve } from 'node:path'
import { app, BrowserWindow, dialog, ipcMain, type IpcMainEvent, type IpcMainInvokeEvent, Menu, protocol, screen, shell } from 'electron'
import { createHandler, type Handler } from '../../player/server/app.ts'
import { Library } from '../../player/server/library.ts'
import type { Command } from '../../player/src/desktop.ts'
import { SCORE_SUFFIXES } from '../../player/src/song.ts'
import { readSettings, writeSettings } from './settings.ts'
import { Updater } from './updater.ts'

/** 标题栏的高度，和 player/src/components/TitleBar.vue 里的一样 */
const TITLE_BAR = 40
/** 页面的地址。用自己的协议，不在本机开端口；地址固定，页面记在 localStorage 里的设置才留得住 */
const ORIGIN = 'bapu://player'
const WEB = app.isPackaged ? join(process.resourcesPath, 'web') : resolve(import.meta.dirname, '../../player/dist')
const DEFAULT_LIBRARY = app.isPackaged ? join(app.getPath('userData'), 'library') : resolve(import.meta.dirname, '../../out/library')

protocol.registerSchemesAsPrivileged([
  { scheme: 'bapu', privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true, codeCache: true } },
])

// 开发时另用一份数据，不和装好的抢窗口
if (!app.isPackaged) app.setPath('userData', `${app.getPath('userData')}-dev`)
const settingsFile = join(app.getPath('userData'), 'settings.json')
const settings = readSettings(settingsFile)
const save = () => writeSettings(settingsFile, settings)

let library: Library
let handle: Handler
let win: BrowserWindow | null = null
let updater: Updater

function useLibrary(folder: string) {
  library = new Library(folder)
  handle = createHandler(library, WEB)
}

const pageOf = (id = '') => `${ORIGIN}/${id && `#${id}`}`

/** 命令行里的文件：双击谱、把谱拖到图标上都是这样传进来的 */
async function filesIn(argv: string[], cwd: string): Promise<string[]> {
  const paths = argv.slice(1).filter(a => !a.startsWith('-')).map(a => resolve(cwd, a))
  const files = await Promise.all(paths.map(async p => (await stat(p).catch(() => null))?.isFile() && extname(p) !== '.js'))
  return paths.filter((_, i) => files[i])
}

/** 加进曲库，返回最后一份的 id */
async function add(files: string[]): Promise<string | undefined> {
  let last: string | undefined
  for (const file of files) {
    try {
      last = await library.add(basename(file), await readFile(file))
    } catch (e) {
      dialog.showErrorBox(`打不开 ${basename(file)}`, (e as Error).message)
    }
  }
  return last
}

async function open(files: string[]) {
  const id = await add(files)
  if (!win) return void createWindow(id)
  // 只换 #，页面不重新加载
  if (id) await win.loadURL(pageOf(id))
}

async function pickScores() {
  const { filePaths } = await dialog.showOpenDialog({
    properties: ['openFile', 'multiSelections'],
    filters: [{ name: '乐谱', extensions: SCORE_SUFFIXES.map(s => s.slice(1)) }],
  })
  if (filePaths.length) await open(filePaths)
}

async function pickLibrary() {
  const { filePaths: [folder] } = await dialog.showOpenDialog({
    title: '选择曲库文件夹', defaultPath: library.root, properties: ['openDirectory', 'createDirectory'],
  })
  if (!folder || resolve(folder) === library.root) return
  settings.library = folder
  save()
  useLibrary(folder)
  // 先离开再回来：同一个地址只差 # 时不会重新加载
  await win?.loadURL('about:blank')
  await win?.loadURL(pageOf())
}

const zoom = (by: number) => {
  const page = win?.webContents
  if (!page) return
  page.zoomLevel = by && Math.max(-3, Math.min(3, page.zoomLevel + by))
  fitTitleBar()
}

/** 页面里的标题栏跟着缩放变高，窗口按钮也要一样高 */
const fitTitleBar = () => win?.setTitleBarOverlay({ height: Math.round(TITLE_BAR * win.webContents.zoomFactor) })

const commands: Record<Command, () => unknown> = {
  'open': pickScores,
  'pick-library': pickLibrary,
  'show-library': async () => {
    // 新装的还没有这个文件夹
    await mkdir(library.root, { recursive: true })
    await shell.openPath(library.root)
  },
  'zoom-in': () => zoom(0.5),
  'zoom-out': () => zoom(-0.5),
  'zoom-reset': () => zoom(0),
  'fullscreen': () => win?.setFullScreen(!win.isFullScreen()),
  'check-update': () => updater.check(),
  'install-update': () => updater.install(),
  'quit': () => app.quit(),
}

/** 菜单画在页面里（TitleBar.vue），这一份看不见，只管快捷键 */
function bindKeys() {
  const key = (accelerator: string, command: Command) => ({ label: command, accelerator, click: () => commands[command]() })
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    {
      label: 'keys',
      submenu: [
        key('CmdOrCtrl+O', 'open'), key('CmdOrCtrl+=', 'zoom-in'), key('CmdOrCtrl+Plus', 'zoom-in'), key('CmdOrCtrl+-', 'zoom-out'),
        key('CmdOrCtrl+0', 'zoom-reset'), key('F11', 'fullscreen'), key('CmdOrCtrl+Q', 'quit'), { role: 'toggleDevTools' },
      ],
    },
  ]))
}

function listen() {
  /** 只听自己页面的 */
  const ours = (e: IpcMainEvent | IpcMainInvokeEvent) => !!e.senderFrame?.url.startsWith(`${ORIGIN}/`)
  ipcMain.handle('run', async (e, command: Command) => {
    if (ours(e) && Object.hasOwn(commands, command)) await commands[command]()
  })
  ipcMain.handle('info', e => ours(e) ? { version: app.getVersion(), update: updater.current } : null)
  ipcMain.on('paint', (e, { symbol, background }: { symbol: string; background: string }) => {
    if (!ours(e) || ![symbol, background].every(c => /^#[0-9a-f]{6}$/.test(c))) return
    settings.colors = { symbol, background }
    win?.setTitleBarOverlay({ symbolColor: symbol })
    win?.setBackgroundColor(background)
  })
}

/** 上次的位置；那块屏幕已经拔掉了就只留大小 */
function lastBounds() {
  const b = settings.bounds
  if (!b) return { width: 1280, height: 860 }
  const { workArea: a } = screen.getDisplayMatching(b)
  const seen = b.x < a.x + a.width && b.x + b.width > a.x && b.y < a.y + a.height && b.y >= a.y - 10
  return seen ? b : { width: b.width, height: b.height }
}

function createWindow(id?: string) {
  const w = win = new BrowserWindow({
    ...lastBounds(), minWidth: 480, minHeight: 400, title: '曲谱', show: false,
    backgroundColor: settings.colors?.background,
    // 标题栏由页面画，只留系统的三个窗口按钮，透明地叠在上面
    titleBarStyle: 'hidden',
    titleBarOverlay: { color: '#00000000', symbolColor: settings.colors?.symbol, height: TITLE_BAR },
    webPreferences: { preload: resolve(import.meta.dirname, '../src/preload.cjs'), sandbox: true, contextIsolation: true, nodeIntegration: false },
  })
  if (settings.maximized) w.maximize()
  w.once('ready-to-show', () => w.show())
  // 上次的缩放，页面打开后才读得到
  w.webContents.on('did-finish-load', fitTitleBar)
  w.on('close', () => {
    settings.bounds = w.getNormalBounds()
    settings.maximized = w.isMaximized()
    save()
  })
  w.on('enter-full-screen', () => w.webContents.send('fullscreen', true))
  w.on('leave-full-screen', () => w.webContents.send('fullscreen', false))
  w.on('closed', () => { win = null })
  // 外面的链接交给浏览器，窗口里只放自己的页面
  w.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('https://')) shell.openExternal(url)
    return { action: 'deny' }
  })
  w.webContents.on('will-navigate', (e) => {
    if (!e.url.startsWith(`${ORIGIN}/`)) e.preventDefault()
  })
  w.loadURL(pageOf(id))
}

if (!app.requestSingleInstanceLock()) app.quit()
else {
  // 已经开着时再打开一份谱：交给开着的那个窗口
  app.on('second-instance', async (_, argv, cwd) => {
    await open(await filesIn(argv, cwd))
    if (win?.isMinimized()) win.restore()
    win?.focus()
  })
  app.on('window-all-closed', () => app.quit())
  // 不能在顶层 await：Electron 等这个文件跑完才算准备好
  app.whenReady().then(async () => {
    useLibrary(settings.library ?? DEFAULT_LIBRARY)
    protocol.handle('bapu', req => handle(req))
    updater = new Updater(update => win?.webContents.send('update', update))
    listen()
    bindKeys()
    const id = await add(await filesIn(process.argv, process.cwd()))
    createWindow(id)
  })
}
