/** 桌面应用（desktop/）给页面的接口。在浏览器里打开时没有 */
export type Command =
  | 'open' | 'pick-library' | 'show-library'
  | 'zoom-in' | 'zoom-out' | 'zoom-reset' | 'fullscreen'
  | 'check-update' | 'install-update' | 'quit'

export type Update =
  | { state: 'idle' | 'checking' | 'latest' }
  /** 开发时、没装好的应用不能更新 */
  | { state: 'off' }
  | { state: 'downloading'; version: string; percent: number }
  | { state: 'ready'; version: string }
  | { state: 'error'; message: string }

export interface Desktop {
  run(command: Command): Promise<void>
  /** 窗口按钮和窗口底色跟着页面的配色走，颜色写成 #rrggbb */
  paint(colors: { symbol: string; background: string }): void
  info(): Promise<{ version: string; update: Update }>
  onUpdate(listener: (update: Update) => void): void
  /** 进出全屏。全屏时没有窗口按钮 */
  onFullscreen(listener: (on: boolean) => void): void
}

export const desktop = (globalThis as { desktop?: Desktop }).desktop
