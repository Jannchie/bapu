// 设计 token 和共用组件类（.btn、.segmented、.popover……）在 harl-ui；这里只把颜色名指到那套 token 上。
import { icons } from 'harl-ui/uno'
import { defineConfig, presetWind4 } from 'unocss'

export default defineConfig({
  theme: {
    font: {
      sans: 'var(--font-sans)',
      mono: 'var(--font-mono)',
    },
    colors: {
      ground: 'var(--surface)',
      rail: 'var(--bg)',
      line: 'var(--line)',
      accent: 'var(--info)',
      danger: 'var(--danger)',
      ink: {
        DEFAULT: 'var(--text)',
        muted: 'var(--text-2)',
        soft: 'var(--text-3)',
      },
    },
  },
  shortcuts: {
    num: 'tabular-nums',
    'ink-muted': 'text-ink-muted',
    'ink-soft': 'text-ink-soft',
  },
  presets: [
    presetWind4({
      dark: {
        dark: '[data-scheme="dark"]',
        light: '[data-scheme="light"]',
      },
    }),
    icons(),
  ],
})
