import { createApp } from 'vue'
import App from './App.vue'
// 顺序有讲究：组件类在工具类之前、token 在之后。同一个元素上工具类赢，token 盖掉预设里同名的变量；最后是本地这一层
import '@roku-ui/vue/reset.css'
import '@roku-ui/vue/components.css'
import 'virtual:uno.css'
import '@roku-ui/vue/tokens.css'
import 'bapu-player/style.css'

createApp(App).mount('#app')
