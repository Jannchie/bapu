import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import UnoCSS from 'unocss/vite'

export default defineConfig({
  plugins: [vue(), UnoCSS()],
  // harl-ui 是直接引源码的本地包：保证它和页面用同一份 vue
  resolve: { dedupe: ['vue'] },
  server: {
    port: 5173,
    // Windows 上 Git Bash 崩溃会写 bash.exe.stackdump，被锁时 watcher 读到 EBUSY 会让 vite 退出
    watch: { ignored: ['**/*.stackdump'] },
    proxy: { '/api': 'http://127.0.0.1:8765' },
  },
  build: {
    // alphaTab 单独一块，只在打开乐谱时加载
    chunkSizeWarningLimit: 1600,
  },
})
