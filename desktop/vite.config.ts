import { defineConfig } from 'vite'

// 主进程打成一个文件：播放器的曲库服务也在里面，装好的应用不带 node_modules
export default defineConfig({
  ssr: { noExternal: true, external: ['electron'] },
  build: { ssr: 'src/main.ts', target: 'node24', rolldownOptions: { output: { entryFileNames: 'main.js' } } },
})
