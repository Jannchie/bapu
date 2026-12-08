import { createApp } from 'vue'
import App from './App.vue'
// 共用的组件类在工具类之前、token 在之后：同一个元素上工具类赢，token 盖掉预设里同名的变量；最后是本地这一层
import 'harl-ui/components.css'
import 'virtual:uno.css'
import 'harl-ui/tokens.css'
import './style.css'

createApp(App).mount('#app')
