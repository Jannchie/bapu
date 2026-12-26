import { useScheme } from '@roku-ui/vue'

/** 深浅色，整个应用共用一份。首帧由 index.html 里的内联脚本按同一个 key 设好 */
export const { mode: schemeMode, scheme, cycle: cycleScheme } = useScheme({ storageKey: 'bapu.scheme' })
