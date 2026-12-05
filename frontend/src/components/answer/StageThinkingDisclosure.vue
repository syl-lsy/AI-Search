<script setup lang="ts">
/**
 * StageThinkingDisclosure — 阶段折叠思考链（v1.49 增，B23/REQ-070；frontend-api.md §5 Timeline 行）。
 *
 * - 挂载于 Timeline 阶段行下；仅当该段思考链非空才渲染入口（无空区块原则，api.md §7.2——
 *   模型未产出思维链 / thinking 档位关 / fast thinking=low 低档思考流可能极短或为空）；
 * - **默认折叠**；button 头 + 向下箭头 + `aria-expanded`/`aria-controls`、Tab 可达；
 * - 点击展开后按流逝（打字机）方式播放显示思考链全文——回看态同样播放（非一次性整段）；
 *   running 期展开 = 实时跟随 delta；播放中再点收起、数据不丢（进度保留，重开续播）；
 * - 聚合帧整体替换（v1.52 形态二——content 非既有前缀追加形态）→ 播放进度归零重播（权威值语义）；
 * - 渲染走 `renderPlainMarkdown`（markdown-it + DOMPurify 净化、不解析 [n]、不产标题 id）——
 *   思考链为模型输出原文、可能回显外部网页片段，禁 v-html 直渲原文、不经 AnswerRenderer 引用解析
 *   （frontend-api.md §3 生命周期 16 渲染口径）；
 * - 渲染节奏遵守 streaming-buffer 规范（§8）：打字机推进 = 前端渲染节奏（floor 2 字符 + 积压×k
 *   每帧消费，与传输层同参数族——一次性全文 delta〔plan/reflect v1.54〕与流式增量对用户观感一致，
 *   store 侧零分支）；markdown 重解析经 useThrottledSource 70ms 限频批（规则 14）；
 *   折叠态（v-show 隐藏）跳过重渲——挂载时初渲一次，展开时按最新进度统一渲染（ThinkingPanel 先例）；
 * - 播放中自动滚到底部（max-height 限高内部滚动容器）——F4 修复：仅当用户接近底部
 *   （距底 ≤80px）才跟随，上滚阅读不被拉回、滚回贴底恢复（streaming-buffer 规则 19/20）。
 */
import { computed, nextTick, ref, shallowRef, watch } from 'vue'

import UiIcon from '@/components/icons/UiIcon.vue'
import { renderPlainMarkdown } from '@/components/markdown/renderer'
import type { RenderedMarkdown } from '@/components/markdown/renderer'
import { useThrottledSource } from '@/components/markdown/renderThrottle'

const props = defineProps<{
  /** 该阶段段思考链全文（turnStore thinkingByStage[segId]；空串由父级门控不渲染，组件内再兜底） */
  content: string
  /** 该段所属阶段行是否 running（实时 delta 跟随期；头部打字光标依据之一） */
  streaming: boolean
}>()

const open = ref(false)
/** 打字机已显示字符数（播放进度；收起不重置——重开续播，「数据不丢」口径） */
const shownCount = ref(0)
const playing = ref(false)
let timer: ReturnType<typeof setTimeout> | null = null

/** 每帧最低消费 floor（streaming-buffer 规则 9 参数表缺省 2：队列空时打字感下限） */
const MIN_CHARS_PER_TICK = 2
/** 追赶系数 k（规则 9 参数表缺省 0.12：积压大加速追平，播放总时长 ~1s 量级收敛） */
const CATCH_UP = 0.12
/** 打字机帧间隔（16ms≈一帧；rAF 不可用/测试环境的 setTimeout 兜底同款节奏） */
const TICK_MS = 16
/** 贴底判定阈值（F4 修复：规则 19/20 距离阈值判定参数表范围 24~96px，取 80px 容忍一行渲染抖动） */
const SCROLL_FOLLOW_THRESHOLD_PX = 80

function stopPlayback(): void {
  playing.value = false
  if (timer !== null) {
    clearTimeout(timer)
    timer = null
  }
}

function tick(): void {
  timer = null
  const total = props.content.length
  if (!open.value || shownCount.value >= total) {
    playing.value = false
    return
  }
  const backlog = total - shownCount.value
  shownCount.value = Math.min(
    total,
    shownCount.value + Math.max(MIN_CHARS_PER_TICK, Math.ceil(backlog * CATCH_UP)),
  )
  if (shownCount.value < total) {
    playing.value = true
    timer = setTimeout(tick, TICK_MS)
  } else {
    playing.value = false
  }
}

function startPlayback(): void {
  if (shownCount.value >= props.content.length) return // 已播完/无增量：不重播（重开即全文）
  playing.value = true
  if (timer === null) timer = setTimeout(tick, TICK_MS)
}

watch(open, (isOpen) => {
  if (isOpen) startPlayback()
  else stopPlayback()
})

// 内容变化（§3 生命周期 16 两形态）：前缀追加（delta 流式/合帧分批）→ 进度保留续播；
// 非前缀整体替换（聚合帧权威全文）→ 进度归零、展开态即重播
watch(
  () => props.content,
  (next, prev) => {
    const prevShown = prev.slice(0, shownCount.value)
    if (shownCount.value > next.length || !next.startsWith(prevShown)) {
      shownCount.value = 0
    }
    if (open.value) startPlayback()
  },
)

const shownText = computed(() => props.content.slice(0, shownCount.value))

// 初渲一次（折叠态 DOM 恒存在，v-show 仅隐藏）；展开/播放期经限频源驱动重解析（规则 14/17）
const rendered = shallowRef<RenderedMarkdown>(renderPlainMarkdown(shownText.value))
const throttledShown = useThrottledSource(() => shownText.value)
const bodyEl = ref<HTMLElement | null>(null)

// F4 修复：展开态滚动跟随窗口——仅当用户接近底部（距底 ≤80px）才自动滚底；
// 用户上滚阅读时视口不被拉回，滚回贴底恢复跟随（streaming-buffer 规则 19/20）
const nearBottom = ref(true)
function onBodyScroll(): void {
  const el = bodyEl.value
  if (el === null) return
  nearBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight <= SCROLL_FOLLOW_THRESHOLD_PX
}

watch([throttledShown, open], ([source, isOpen]) => {
  if (!isOpen) return // 折叠态跳过重渲（不可见不烧渲染；展开时按最新进度统一渲染）
  rendered.value = renderPlainMarkdown(source)
  void nextTick(() => {
    const el = bodyEl.value
    if (el !== null && nearBottom.value) el.scrollTop = el.scrollHeight // 打字机跟随（贴底窗口内）
  })
})

const bodyId = `stage-thinking-${Math.random().toString(36).slice(2, 8)}`
/** 头部打字光标：实时 delta 跟随期（streaming）或流逝播放进行中 */
const busy = computed(() => props.streaming || playing.value)
</script>

<template>
  <section v-if="content.length > 0" class="stage-thinking" data-testid="stage-thinking">
    <button
      type="button"
      class="st-head"
      :aria-expanded="open ? 'true' : 'false'"
      :aria-controls="bodyId"
      :title="open ? $t('timeline.thinkingCollapse') : $t('timeline.thinkingExpand')"
      data-testid="stage-thinking-toggle"
      @click="open = !open"
    >
      <UiIcon name="i-chev-d" size="sm" class="chev" />
      {{ $t('timeline.thinkingLabel') }}
      <span v-if="busy" class="caret" aria-hidden="true"></span>
    </button>
    <div v-show="open" :id="bodyId" ref="bodyEl" class="st-body" data-testid="stage-thinking-body" @scroll="onBodyScroll">
      <!-- rendered.html = renderPlainMarkdown 产物（DOMPurify 净化后 HTML）；原文不直接 v-html -->
      <div class="st-md" v-html="rendered.html" />
    </div>
  </section>
</template>

<style scoped>
.stage-thinking {
  margin-top: var(--space-2);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-bg-primary);
}
.st-head {
  width: 100%;
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
  color: var(--color-text-secondary);
  font-size: var(--text-sm);
}
.st-head:hover {
  color: var(--color-text-primary);
}
.st-head .chev {
  transition: transform var(--duration-base) var(--ease-out);
}
.st-head[aria-expanded='true'] .chev {
  transform: rotate(180deg);
}
.st-body {
  padding: var(--space-2) var(--space-3) var(--space-3);
  border-top: 1px solid var(--color-border-faint);
}
.st-md {
  font-size: var(--text-sm);
  line-height: 1.6;
  color: var(--color-text-tertiary);
  max-height: 280px;
  overflow-y: auto;
}
.st-md :deep(p) {
  margin: 0 0 var(--space-2);
}
</style>
