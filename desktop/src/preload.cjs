// 沙箱里的 preload 只能是 CommonJS。接口的类型在 player/src/desktop.ts
const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('desktop', {
  run: command => ipcRenderer.invoke('run', command),
  paint: colors => ipcRenderer.send('paint', colors),
  info: () => ipcRenderer.invoke('info'),
  onUpdate: listener => void ipcRenderer.on('update', (_, update) => listener(update)),
  onFullscreen: listener => void ipcRenderer.on('fullscreen', (_, on) => listener(on)),
})
