<script setup lang="ts">
/**
 * MemoryAppliedBadge — 命中胶囊（REQ-040 记忆命中透明化，M6 批次 6；frontend-api.md §5
 * MemoryAppliedBadge 行批次 6 消费激活注 v1.53 + §3 派发表 memory 行；memory-api.md §5.2；
 * 设计稿 07-memory C 区 C-1 照稿——badge 行 + 点击展开条目浮层）。
 *
 * 数据面（§5 v1.53 注）：§7.2 `memory` 事件实时 + 2.5 `memory_hits` 终态对账双源同字段
 * （turnStore `turn.memory_hits` 投影，stores/turn.ts applyEvent case 'memory' + reconcile
 * `memory_hits ?? null`）——本组件纯渲染，挂载点归 TurnBlock（memory_hits 非空才挂载：
 * 无此事件不渲染区块惯例；无痕轮后端不发送本事件，双门控下零痕）。
 *
 * 形态（设计稿 C-1 照稿）：胶囊钮「已应用 {n} 条个人记忆」（i-memory 图标 + chevron）+
 * aria-expanded/aria-controls；默认折叠，点击展开/收起。展开条目 = category 徽标 +
 * channel 徽标（rewrite 查询改写 / prompt 回答提示 / profile 画像）+ text_head + 相关度
 * score（D10 数值呈现——契约明文下发 score，与 B22 审批预览「分数不下发禁渲染」不同域）；
 * profile_used=true 附加行「已结合个人画像」（score 面无值不渲染）。D10 附注：展开条目
 * 不携带跳转列表定位/删除入口（实现批先不带——提案面）。
 *
 * 安全面：text_head 为用户记忆文本（user 域内容）——沿 ask 钉定与 SnapshotModal 同源卫生链：
 * DOMPurify 先消毒再文本插值（文本插值已转义、消毒层纵深防御；禁 v-html）。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import DOMPurify from 'dompurify'

import UiIcon from '@/components/icons/UiIcon.vue'
import type { MemoryChannel, MemoryHits } from '@/types/api'

const props = defineProps<{ hits: MemoryHits }>()

const { t } = useI18n()

/** 默认折叠（设计稿 C-1 展开态为演示形态；点击展开/收起） */
const expanded = ref(false)

/** 展开面板 id（aria-controls 锚点；首条 memory_id 派生——UUID 轮内唯一，空 items 回落常量） */
const panelId = computed(
  () => `memory-applied-panel-${props.hits.items[0]?.memory_id ?? 'empty'}`,
)

/**
 * category 徽标文案（MemoryItemRow categoryText 同款映射——memory.categoryStyle 等 7 键既有面，
 * 零新词条）；channel 三值徽标（channelRewrite/channelPrompt/channelProfile 本批实现键）。
 */
function categoryLabel(category: string): string {
  return t(`memory.category${category.charAt(0).toUpperCase()}${category.slice(1)}`)
}

function channelLabel(channel: MemoryChannel): string {
  const key = channel === 'rewrite' ? 'memory.channelRewrite' : channel === 'prompt' ? 'memory.channelPrompt' : 'memory.channelProfile'
  return t(key)
}

/** channel 徽标着色（profile 通道 kb 色、rewrite accent 色、prompt outline 中性——设计稿 C-1 形态） */
function channelClass(channel: MemoryChannel): string {
  if (channel === 'profile') return 'badge-kb'
  if (channel === 'rewrite') return 'badge-accent'
  return 'badge-outline'
}

/**
 * text_head DOMPurify 纵深（§8 安全铁律——SnapshotModal 同源卫生链：先消毒再文本插值；
 * DOMPurify 剥离标签与属性为设计内接受的取舍，消毒纵深优先于逐字保真）。
 */
function sanitizedText(text: string): string {
  return DOMPurify.sanitize(text)
}

/** 相关度数值（D10：契约下发的 score 数值呈现，两位小数定形） */
function scoreText(score: number): string {
  return t('memory.appliedScore', { score: score.toFixed(2) })
}
</script>

<template>
  <div class="mem-applied">
    <button
      type="button"
      class="mem-badge"
      data-testid="memory-applied-badge"
      :aria-expanded="expanded ? 'true' : 'false'"
      :aria-controls="panelId"
      @click="expanded = !expanded"
    >
      <UiIcon name="i-memory" size="sm" />
      <span>{{ $t('memory.appliedBadge', { n: hits.items.length }) }}</span>
      <UiIcon name="i-chev-d" size="sm" :class="{ flip: expanded }" />
    </button>

    <div v-if="expanded" :id="panelId" class="applied-panel" data-testid="memory-applied-panel">
      <div class="ap-head">{{ $t('memory.appliedPanelTitle') }}</div>
      <div
        v-for="item in hits.items"
        :key="item.memory_id"
        class="ap-row"
        :data-testid="`memory-applied-row-${item.memory_id}`"
      >
        <span class="badge badge-outline">{{ categoryLabel(item.category) }}</span>
        <span class="badge" :class="channelClass(item.channel)">{{ channelLabel(item.channel) }}</span>
        <span class="ap-txt">{{ sanitizedText(item.text_head) }}</span>
        <span class="ap-score">{{ scoreText(item.score) }}</span>
      </div>
      <div v-if="hits.profile_used" class="ap-row is-profile" data-testid="memory-applied-profile">
        <span class="badge badge-kb">{{ $t('memory.channelProfile') }}</span>
        <span class="ap-txt">{{ $t('memory.appliedProfileUsed') }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 胶囊行（设计稿 07 .mem-badge 形态照稿：淡底圆角胶囊钮，答案区顶部） */
.mem-applied {
  margin-bottom: var(--space-4);
}
.mem-badge {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
  background: var(--color-surface-hover);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-full);
  padding: var(--space-1) var(--space-3);
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
  color: var(--color-text-secondary);
  cursor: pointer;
}
.mem-badge:hover {
  color: var(--color-text-primary);
  border-color: var(--color-border-strong);
}
.mem-badge .flip {
  transform: rotate(180deg);
}
/* 展开浮层（设计稿 .applied-panel 形态照稿：surface 卡 + 行列表） */
.applied-panel {
  margin-top: var(--space-2);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
}
.ap-head {
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  margin-bottom: var(--space-2);
}
.ap-row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-2) 0;
  font-size: var(--text-sm);
}
.ap-row + .ap-row {
  border-top: 1px solid var(--color-border);
}
.ap-row.is-profile {
  color: var(--color-text-secondary);
}
.ap-txt {
  flex: 1;
  min-width: 0;
  color: var(--color-text-primary);
  overflow-wrap: anywhere;
}
.ap-score {
  flex: none;
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  font-variant-numeric: tabular-nums;
}
</style>
