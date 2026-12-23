<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NButton, NIcon, NModal, NScrollbar, NTooltip } from 'naive-ui'
import { SearchOutline } from '@vicons/ionicons5'
import type { GlobalSearchItem } from './types'

defineOptions({ name: 'LmGlobalSearch' })

interface Props {
  /** 搜索数据源:页面导航 + 快捷操作,由外部按权限过滤后传入 */
  items: GlobalSearchItem[]
  /** 输入框占位文案 */
  placeholder?: string
  /** 是否注册 Ctrl/⌘+K 全局快捷键 */
  hotkey?: boolean
  /** 最近使用记录的 localStorage key;不传则不记录。建议按应用区分,如 llmpod:admin:search-recent */
  recentKey?: string
  /** 触发形态:icon 头部图标按钮(默认) / bar 侧栏搜索框 */
  variant?: 'icon' | 'bar'
  /** bar 形态的折叠态:收起占位文字与快捷键,宽度收成方形图标按钮 */
  collapsed?: boolean
  /** 构建期预计算的 label → [全拼, 首字母] 映射(零运行时 pinyin-pro 开销) */
  pinyinMap?: Readonly<Record<string, readonly [string, string]>>
  /** 构建期预计算的单字 → 拼音映射(动态 label 兜底) */
  pinyinChars?: Readonly<Record<string, string>>
}

const props = withDefaults(defineProps<Props>(), {
  placeholder: '搜索页面或操作',
  hotkey: true,
  recentKey: undefined,
  variant: 'icon',
  collapsed: false,
  pinyinMap: undefined,
  pinyinChars: undefined,
})

const show = ref(false)
const keyword = ref('')
const activeIndex = ref(0)
const inputRef = ref<HTMLInputElement>()
const listRef = ref<HTMLElement>()
/** 打开前记住的待恢复焦点元素:仅在取消关闭(Esc/遮罩/Ctrl+K)时恢复,选中条目跳转/执行时清空 */
let restoreTarget: HTMLElement | null = null
/** 键鼠隔离:键盘 ↑/↓ 滚动列表时鼠标可能静止在某行上触发伪 hover,须真实指针位移才切回鼠标高亮 */
let ignoreMouseSelection = false
let lastPointerX = -1
let lastPointerY = -1
const LISTBOX_ID = 'lm-global-search-listbox'
const optionIdOf = (index: number) => `lm-global-search-option-${index}`

const isMac = /Mac|iPhone|iPad/.test(navigator.platform)

/** 单项搜索索引:label 小写 + 拼音全拼/首字母 + 关键词,按 item 缓存(WeakMap 随数据源回收) */
interface SearchIndex {
  labelLower: string
  pinyinFull: string
  pinyinFirst: string
  keywords: string[]
}
let indexCache = new WeakMap<GlobalSearchItem, SearchIndex>()

watch(
  [() => props.pinyinMap, () => props.pinyinChars],
  () => {
    indexCache = new WeakMap()
  },
)

/** 通过构建期静态拼音表 O(1) 解析全拼/首字母,未收录的动态文案按单字表兜底。 */
function resolveStaticPinyin(label: string): readonly [string, string] {
  const exact = props.pinyinMap?.[label]
  if (exact) return exact
  const chars = props.pinyinChars
  if (!chars) return ['', '']
  let full = ''
  let first = ''
  for (const ch of label) {
    const py = chars[ch]
    if (py) {
      full += py
      first += py[0] ?? ''
    } else {
      const lower = ch.toLowerCase()
      full += lower
      first += lower
    }
  }
  return [full, first]
}

function getIndex(item: GlobalSearchItem): SearchIndex {
  let index = indexCache.get(item)
  if (!index) {
    const [pinyinFull, pinyinFirst] = resolveStaticPinyin(item.label)
    index = {
      labelLower: item.label.toLowerCase(),
      pinyinFull,
      pinyinFirst,
      keywords: (item.keywords ?? []).map((word) => word.toLowerCase()),
    }
    indexCache.set(item, index)
  }
  return index
}

/** 单 token 匹配打分:越小越靠前,-1 未命中;label 优先,拼音(未加载时跳过)次之,关键词兜底 */
function tokenScore(index: SearchIndex, token: string): number {
  if (index.labelLower.startsWith(token)) return 0
  if (index.labelLower.includes(token)) return 1
  if (index.pinyinFirst && index.pinyinFirst.startsWith(token)) return 2
  if (index.pinyinFull && index.pinyinFull.startsWith(token)) return 3
  if (
    index.pinyinFirst && index.pinyinFirst.includes(token) ||
    index.pinyinFull && index.pinyinFull.includes(token)
  ) return 4
  if (index.keywords.some((word) => word.startsWith(token))) return 5
  if (index.keywords.some((word) => word.includes(token))) return 6
  return -1
}

/** 组名 → 排序权重:按各组在数据源中首次出现的位置,保证搜索结果组不交错 */
const groupOrder = computed(() => {
  const order = new Map<string, number>()
  for (const item of props.items) {
    if (!order.has(item.group)) order.set(item.group, order.size)
  }
  return order
})

/** 最近使用:localStorage 持久化的 key 列表,最新在前,最多 RECENT_MAX 条 */
const RECENT_MAX = 5

function readRecentKeys(): string[] {
  if (!props.recentKey) return []
  try {
    const keys: unknown = JSON.parse(localStorage.getItem(props.recentKey) ?? '[]')
    return Array.isArray(keys) ? keys.filter((key): key is string => typeof key === 'string') : []
  } catch {
    return []
  }
}

const recentKeys = ref<string[]>(readRecentKeys())

function pushRecent(key: string) {
  if (!props.recentKey) return
  recentKeys.value = [key, ...recentKeys.value.filter((item) => item !== key)].slice(0, RECENT_MAX)
  localStorage.setItem(props.recentKey, JSON.stringify(recentKeys.value))
}

/** 过滤:空白展示全部(最近使用置顶为独立组);多 token(空格分隔)要求全部命中,组序稳定、组内按总分排序 */
const filtered = computed(() => {
  const tokens = keyword.value.trim().toLowerCase().split(/\s+/).filter(Boolean)
  if (!tokens.length) {
    if (!recentKeys.value.length) return props.items
    const recentSet = new Set(recentKeys.value)
    const recentItems = recentKeys.value
      .map((key) => props.items.find((item) => item.key === key))
      .filter((item): item is GlobalSearchItem => item !== undefined)
      .map((item) => ({ ...item, group: '最近使用' }))
    return [...recentItems, ...props.items.filter((item) => !recentSet.has(item.key))]
  }
  return props.items
    .map((item) => {
      const index = getIndex(item)
      let score = 0
      for (const token of tokens) {
        const single = tokenScore(index, token)
        if (single < 0) return null
        score += single
      }
      return { item, score }
    })
    .filter((entry): entry is { item: GlobalSearchItem; score: number } => entry !== null)
    .sort(
      (a, b) =>
        (groupOrder.value.get(a.item.group) ?? 0) - (groupOrder.value.get(b.item.group) ?? 0) ||
        a.score - b.score,
    )
    .map((entry) => entry.item)
})

/** 展示行:filtered 已保证同组连续(组序取首次出现位置,组内按分数),groupStart 标记段首 */
const rows = computed(() =>
  filtered.value.map((item, index) => ({
    item,
    index,
    groupStart: index === 0 || filtered.value[index - 1].group !== item.group,
  })),
)

const activeOptionId = computed(() =>
  rows.value.length > 0 && activeIndex.value >= 0 && activeIndex.value < rows.value.length
    ? optionIdOf(activeIndex.value)
    : undefined,
)

watch(keyword, () => {
  activeIndex.value = 0
})

watch(show, (visible) => {
  if (visible) return
  // 离场过渡期间 v-show 尚未置 display:none,先主动让出搜索框焦点避免残留在淡出中的输入框内
  if (inputRef.value && document.activeElement === inputRef.value) {
    inputRef.value.blur()
  }
  const target = restoreTarget
  restoreTarget = null
  if (!target || !target.isConnected) return
  void nextTick(() => {
    // 等待 VFocusTrap 完成 deactivate 移除捕获阶段 focus 监听后再归还焦点;
    // 若面板已重新打开或焦点已被其他交互(如新弹窗/页面元素)接管,不再抢回。
    if (show.value || !target.isConnected) return
    if (document.activeElement && document.activeElement !== document.body) return
    target.focus({ preventScroll: true })
  })
})

function openPanel(restoreOnCancel: boolean) {
  // 打开前主动让出当前焦点:NModal 内置的 vueuc VFocusTrap 默认 returnFocusOnDeactivated=true
  // 且 NModal 未暴露关闭开关(离场卸载还会二次触发 deactivate)。先 blur 使 VFocusTrap 捕获
  // document.body,防止选中条目跳转页面后把焦点拉回侧栏搜索框或旧元素;取消关闭时的焦点恢复由组件自管。
  const active = document.activeElement
  if (active instanceof HTMLElement && active !== document.body) {
    restoreTarget = restoreOnCancel ? active : null
    active.blur()
  } else {
    restoreTarget = null
  }
  show.value = true
  keyword.value = ''
  activeIndex.value = 0
  ignoreMouseSelection = false
  lastPointerX = -1
  lastPointerY = -1
  void nextTick(() => {
    if (show.value) inputRef.value?.focus()
  })
}

function open() {
  openPanel(false)
}

function onTriggerClick(event: MouseEvent) {
  // 鼠标点击(detail > 0)取消时也不回焦触发按钮,避免残留 focus ring;
  // 键盘触发(detail === 0, 如 Tab 聚焦后按 Enter/Space)取消时回到触发按钮,保留键盘无障碍惯例。
  openPanel(event.detail === 0)
}

function onItemMouseMove(event: MouseEvent, index: number) {
  if (ignoreMouseSelection) {
    if (event.clientX === lastPointerX && event.clientY === lastPointerY) return
    ignoreMouseSelection = false
  }
  lastPointerX = event.clientX
  lastPointerY = event.clientY
  if (activeIndex.value !== index) activeIndex.value = index
}

async function run(item: GlobalSearchItem) {
  // 选中条目即将跳转页面或触发业务操作:放弃恢复打开前焦点,避免跳转后焦点回落到侧栏搜索框或旧元素
  restoreTarget = null
  if (inputRef.value && document.activeElement === inputRef.value) {
    inputRef.value.blur()
  }
  show.value = false
  pushRecent(item.key)
  await item.onSelect()
}

function scrollActiveIntoView() {
  void nextTick(() => {
    listRef.value
      ?.querySelector(`[data-index="${activeIndex.value}"]`)
      ?.scrollIntoView({ block: 'nearest' })
  })
}

function onKeydown(event: KeyboardEvent) {
  // 输入法组词中不触发:IME 回车确认候选词/方向键选词不应执行或抢动高亮项
  if (event.isComposing) return
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    ignoreMouseSelection = true
    const step = event.key === 'ArrowDown' ? 1 : -1
    const total = rows.value.length
    if (total) activeIndex.value = (activeIndex.value + step + total) % total
    scrollActiveIntoView()
    return
  }
  if (event.key === 'Enter') {
    event.preventDefault()
    const target = rows.value[activeIndex.value]
    if (target) void run(target.item)
  }
}

function onGlobalKeydown(event: KeyboardEvent) {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    if (show.value) show.value = false
    else openPanel(true)
  }
}

onMounted(() => {
  if (props.hotkey) window.addEventListener('keydown', onGlobalKeydown)
})
onBeforeUnmount(() => window.removeEventListener('keydown', onGlobalKeydown))

/** label 高亮:仅原文子串命中可高亮(拼音命中无法映射回字符区间,不高亮) */
function labelParts(label: string): { text: string; hit: boolean }[] {
  const tokens = keyword.value.trim().toLowerCase().split(/\s+/).filter(Boolean)
  const ranges: Array<[number, number]> = []
  for (const token of tokens) {
    const at = label.toLowerCase().indexOf(token)
    if (at >= 0) ranges.push([at, at + token.length])
  }
  if (!ranges.length) return [{ text: label, hit: false }]
  ranges.sort((a, b) => a[0] - b[0])
  const parts: { text: string; hit: boolean }[] = []
  let cursor = 0
  for (const [start, end] of ranges) {
    if (start > cursor) parts.push({ text: label.slice(cursor, start), hit: false })
    if (end > cursor) parts.push({ text: label.slice(Math.max(cursor, start), end), hit: true })
    cursor = Math.max(cursor, end)
  }
  if (cursor < label.length) parts.push({ text: label.slice(cursor), hit: false })
  return parts
}

defineExpose({ open })
</script>

<template>
  <!-- 触发入口 · icon 形态:头部纯图标按钮,点击或 Ctrl/⌘+K 唤起 -->
  <n-tooltip v-if="variant === 'icon'" trigger="hover" :delay="500">
    <template #trigger>
      <n-button quaternary circle :aria-label="placeholder" @click="onTriggerClick">
        <template #icon>
          <n-icon :size="18">
            <SearchOutline />
          </n-icon>
        </template>
      </n-button>
    </template>
    {{ placeholder }}({{ isMac ? '⌘K' : 'Ctrl K' }})
  </n-tooltip>

  <!-- 触发入口 · bar 形态:侧栏搜索框,折叠态收成方形图标按钮 -->
  <button
    v-else
    type="button"
    class="h-[3.6rem] flex items-center rounded-[var(--n-border-radius)] border border-line bg-fill-2 text-tertiary cursor-pointer transition-colors hover:bg-fill-4 hover:border-line-strong"
    :class="collapsed ? 'w-[3.6rem] justify-center' : 'w-full gap-[.8rem] px-[1rem]'"
    :aria-label="placeholder"
    @click="onTriggerClick"
  >
    <n-icon :size="16" class="shrink-0">
      <SearchOutline />
    </n-icon>
    <template v-if="!collapsed">
      <span class="flex-1 min-w-0 truncate text-left text-sm">{{ placeholder }}</span>
      <span class="lm-global-search-kbd shrink-0">{{ isMac ? '⌘K' : 'Ctrl K' }}</span>
    </template>
  </button>

  <n-modal v-model:show="show" :auto-focus="false" class="lm-global-search">
    <div
      class="w-[58rem] max-w-[92vw] rounded-[1rem] bg-fill-1 border border-line shadow-2xl overflow-hidden"
    >
      <div class="flex items-center gap-[1rem] px-[1.6rem] border-b border-line">
        <n-icon :size="18" class="text-tertiary shrink-0">
          <SearchOutline />
        </n-icon>
        <input
          ref="inputRef"
          v-model="keyword"
          role="combobox"
          aria-autocomplete="list"
          :aria-expanded="show"
          :aria-controls="LISTBOX_ID"
          :aria-activedescendant="activeOptionId"
          class="flex-1 h-[5.2rem] bg-transparent outline-none text-sm text-strong lm-global-search-input"
          :placeholder="placeholder"
          @keydown="onKeydown"
        />
        <span class="lm-global-search-kbd cursor-pointer" @click="show = false">Esc</span>
      </div>

      <n-scrollbar style="max-height: 40rem">
        <div
          v-if="rows.length"
          :id="LISTBOX_ID"
          ref="listRef"
          role="listbox"
          class="p-[.8rem]"
        >
          <template v-for="row in rows" :key="row.item.key">
            <div
              v-if="row.groupStart"
              class="px-[.8rem] pt-[.8rem] pb-[.4rem] text-xs text-tertiary first:pt-0"
            >
              {{ row.item.group }}
            </div>
            <div
              :id="optionIdOf(row.index)"
              :data-index="row.index"
              role="option"
              :aria-selected="row.index === activeIndex"
              class="flex items-center gap-[1rem] px-[.8rem] h-[3.6rem] rounded-[.6rem] cursor-pointer text-sm"
              :class="row.index === activeIndex ? 'bg-fill-3 text-strong' : 'text-default'"
              @click="run(row.item)"
              @mousemove="onItemMouseMove($event, row.index)"
            >
              <component
                :is="row.item.icon"
                v-if="row.item.icon"
                class="w-[1.6rem] h-[1.6rem] shrink-0 text-icon"
              />
              <span class="flex-1 whitespace-nowrap overflow-hidden text-ellipsis">
                <template v-for="(part, partIndex) in labelParts(row.item.label)" :key="partIndex">
                  <span :class="part.hit ? 'text-primary font-bold' : ''">{{ part.text }}</span>
                </template>
              </span>
              <span v-if="row.index === activeIndex" class="lm-global-search-kbd">Enter</span>
              <span v-if="row.item.meta" class="text-xs text-tertiary shrink-0">{{
                row.item.meta
              }}</span>
            </div>
          </template>
        </div>
        <div v-else class="h-[12rem] flex items-center justify-center text-sm text-tertiary">
          未找到匹配的结果
        </div>
      </n-scrollbar>

      <div
        class="flex items-center gap-[1.6rem] px-[1.6rem] h-[3.6rem] border-t border-line text-xs text-tertiary"
      >
        <span class="flex items-center gap-[.4rem]">
          <span class="lm-global-search-kbd">↑</span>
          <span class="lm-global-search-kbd">↓</span>
          选择
        </span>
        <span class="flex items-center gap-[.4rem]">
          <span class="lm-global-search-kbd">Enter</span>
          打开
        </span>
        <span class="flex items-center gap-[.4rem]">
          <span class="lm-global-search-kbd">Esc</span>
          关闭
        </span>
      </div>
    </div>
  </n-modal>
</template>

<style>
/* 输入框占位符:UnoCSS 66 attributify + placeholder variant 会生成 ::placeholder::placeholder
   非法选择器,改用 CSS 变量在样式层实现占位符着色 */
.lm-global-search-input::placeholder {
  color: var(--c-tertiary);
}

/* kbd 按键样式:非 scoped,modal teleport 到 body 后 scoped 选择器失效 */
.lm-global-search-kbd {
  display: inline-flex;
  align-items: center;
  height: 1.8rem;
  padding: 0 0.5rem;
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
  background: var(--c-fill-2);
  color: var(--c-tertiary);
  font-size: 1.1rem;
  line-height: 1;
  white-space: nowrap;
}

/* 命令面板顶部对齐(默认 flex 居中):跟随主流 Ctrl+K 面板交互 */
.n-modal-container:has(.lm-global-search) {
  align-items: flex-start;
  padding-top: 12vh;
}
</style>
