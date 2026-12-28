import { parseArgs } from 'node:util'
import { createApp } from './app.ts'
import { Library } from './library.ts'

const here = import.meta.dirname
const { values } = parseArgs({
  options: {
    library: { type: 'string', default: `${here}/../../out/library` },
    port: { type: 'string', default: '8766' },
  },
})

const library = new Library(values.library)
createApp(library, `${here}/../dist`).listen(Number(values.port), '127.0.0.1', async () => {
  console.log(`http://localhost:${values.port}  曲库 ${library.root}（${(await library.list()).length} 首）`)
})
