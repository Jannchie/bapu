<script setup lang="ts">
import { RButton, RSidebar, RTree, type TreeNode } from '@roku-ui/vue'
import { computed, ref, watch } from 'vue'
import { cycleScheme, schemeMode } from '../scheme'

/** 曲库里的一首。还在处理的（扒谱）带进度 */
interface Item { id: string; title: string; collection?: string; state?: string; progress?: number }

defineOptions({ name: 'SongLibrary' })
// collapsible：打开了一首歌才能收起（收起后从页头展开）。窄屏上侧栏是抽屉，没有收起
const props = defineProps<{ name: string; jobs: Item[]; selected: string | null; uploading: boolean; addLabel: string; collapsible?: boolean }>()
const emit = defineEmits<{ select: [id: string]; remove: [job: Item]; upload: []; collapse: [] }>()

const query = ref('')
/** 全角半角、大小写都当一样 */
const fold = (s: string) => s.normalize('NFKC').toLowerCase()
const byId = computed(() => new Map(props.jobs.map(j => [j.id, j])))
/** 自己加的在最上面；批量导入的按 collection 里的路径放进文件夹，搜索时平铺。搜索词用空格隔开，每个都要出现在曲名或文件夹名里 */
const nodes = computed(() => {
  type Folder = TreeNode & { children: TreeNode[]; folders: Map<string, Folder>; count: number }
  const folder = (key: string, label: string): Folder => ({ key, label, icon: 'i-jannchie-folder', openIcon: 'i-jannchie-folder-open', children: [], folders: new Map(), count: 0 })
  const words = fold(query.value).split(/\s+/).filter(Boolean)
  const root = folder('', '')
  for (const j of props.jobs) {
    const text = fold(`${j.title} ${j.collection ?? ''}`)
    if (!words.every(w => text.includes(w))) continue
    let at = root
    for (const name of words.length ? [] : (j.collection ?? '').split('/').filter(Boolean)) {
      if (!at.folders.has(name)) at.folders.set(name, folder(`${at.key}/${name}`, name))
      at = at.folders.get(name)!
      at.count++
    }
    at.children.push({ key: j.id, label: j.title })
  }
  const order = (a: TreeNode, b: TreeNode) => a.label.localeCompare(b.label, 'zh')
  const close = (f: Folder): TreeNode[] => {
    const folders = [...f.folders.values()].sort((a, b) => b.count - a.count).map(c => ({ ...c, note: String(c.count), children: close(c) }))
    // 自己加的保持后端的顺序：最近的在前
    return f === root ? [...f.children, ...folders] : [...folders, ...f.children.sort(order)]
  }
  return close(root)
})
const expanded = ref<string[]>(JSON.parse(localStorage.getItem('bapu.folders') ?? '[]'))
watch(expanded, v => localStorage.setItem('bapu.folders', JSON.stringify(v)))

const schemeIcon = computed(() =>
  schemeMode.value === 'system' ? 'i-jannchie-monitor' : schemeMode.value === 'light' ? 'i-jannchie-sun' : 'i-jannchie-moon',
)
const schemeLabel = computed(() =>
  schemeMode.value === 'system' ? '配色：跟随系统' : schemeMode.value === 'light' ? '配色：浅色' : '配色：深色',
)
</script>

<template>
  <RSidebar label="曲库" close-label="关闭">
    <template #header>
      <span class="page-title">{{ name }}</span>
      <div class="ml-auto flex items-center">
        <RButton :icon="schemeIcon" :label="schemeLabel" size="sm" @click="cycleScheme()" />
        <RButton v-if="collapsible" class="max-md:hidden" icon="i-jannchie-panel-left-close" label="收起曲库" size="sm" @click="emit('collapse')" />
      </div>
    </template>

    <template #default="{ close }">
      <RButton class="shrink-0 justify-start" wide icon="i-jannchie-upload" :loading="uploading" @click="emit('upload')">
        {{ uploading ? '上传中…' : addLabel }}
      </RButton>

      <div class="song-search">
        <label class="search-field">
          <span class="i-jannchie-search" aria-hidden="true" />
          <input v-model="query" class="search-field__input" type="search" placeholder="搜索" aria-label="搜索曲库" spellcheck="false">
        </label>
      </div>
      <p v-if="query && !nodes.length" class="px-2.5 text-sm text-text-3">没有找到</p>
      <RTree
        v-model:expanded="expanded" :nodes="nodes" :current="selected ?? undefined" label="曲库"
        @activate="n => { if (byId.has(n.key)) { emit('select', n.key); close() } }"
      >
        <template #meta="{ node }">
          <template v-if="byId.get(node.key)?.state">
            <span v-if="['running', 'queued'].includes(byId.get(node.key)!.state!)" class="num text-xs">{{ Math.round((byId.get(node.key)!.progress ?? 0) * 100) }}%</span>
            <span v-else-if="byId.get(node.key)!.state === 'error'" class="text-xs text-danger">失败</span>
          </template>
        </template>
        <template #actions="{ node }">
          <RButton v-if="byId.get(node.key)" icon="i-jannchie-trash" :label="`删除 ${node.label}`" size="sm" @click.stop="emit('remove', byId.get(node.key)!)" />
        </template>
      </RTree>
    </template>
  </RSidebar>
</template>

<style scoped>
/* 列表很长，滚下去也能接着搜 */
.song-search {
  position: sticky;
  top: 0;
  z-index: 1;
  flex-shrink: 0;
  padding: 0.5rem 0;
  background: var(--ground);
}

.song-search .search-field {
  width: 100%;
}
</style>
