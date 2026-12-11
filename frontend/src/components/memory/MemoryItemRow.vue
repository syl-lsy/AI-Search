<script setup lang="ts">
/**
 * MemoryItemRow — 记忆条目卡（frontend-api.md §5 MemoryView 行 v1.51 P0 ③ + v1.52 P1 行级
 * 操作批次 5 落位）。形态照稿（07 §⑥ mem-card，D5 卡片列表采纳）：text 主体 + category/
 * origin 徽标 + validity 六态视觉区分（D6）+ importance/confidence/usage_count 弱化元数据 +
 * 来源会话追溯链（thread_id/turn_id 非空时展示——REQ-032 可追溯）。
 * P1 行级操作（批次 5，modal 编排归 MemoryView——本组件只 emit）：
 *  - 编辑（§4.6）/删除（§4.7 物理删除唯一出口，视图确认弹窗前置）：全条目可见；
 *  - 恢复（§4.15）：仅可恢复态 superseded/stale/expired/archived 可见（current 无可恢复态
 *    400001、pending_review 归冲突卡 §4.16 分域——均不渲染恢复钮）。
 * A21 GWT⑥ 编辑门控（memory-api v1.12 §4.6）：editDisabled 仅作用于编辑钮（memory_enabled=
 * false → disabled；§4.6 有 403001，ProfileCard editDisabled 同款先例）——删除/恢复钮不受门
 * 零扩面（§4.7/4.15 错误面无 403001）。
 * 文本渲染 = 文本插值（Vue 模板转义）+ DOMPurify 纵深（红线「条目文本一律过 DOMPurify」）——
 * text 为 1~500 字符纯文本，插值前经 sanitize 归一（沿 SnapshotModal excerpt 先例语义）。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import UiIcon from '@/components/icons/UiIcon.vue'
import DOMPurify from 'dompurify'
import type { MemoryItem, MemoryValidity } from '@/types/api'

const props = defineProps<{
  item: MemoryItem
  /** §4.6 403001 门控投影（memory_enabled=false → 编辑钮禁用；v1.12 补登——仅编辑钮，
   * 删除/恢复钮零扩面照常） */
  editDisabled?: boolean
}>()

/** 行级操作事件（载荷=条目本身；确认弹窗/写动作编排归 MemoryView） */
const emit = defineEmits<{
  edit: [item: MemoryItem]
  remove: [item: MemoryItem]
  restore: [item: MemoryItem]
}>()

const { t } = useI18n()

/** §4.15 可恢复态（restore 钮可见性；current/pending_review 不渲染） */
const RESTORABLE: MemoryValidity[] = ['superseded', 'stale', 'expired', 'archived']
const restorable = computed(() => RESTORABLE.includes(props.item.validity))

/** 条目文本纵深消毒（Vue 文本插值本身已转义；DOMPurify 层防契约回归混入 HTML 形态——
 * 「一律过 DOMPurify」红线；结果仍走插值承载、不用 v-html） */
const safeText = computed(() => String(DOMPurify.sanitize(props.item.text)))

/** validity 六态徽标映射（照稿 D6；P0 数据域天然四态，pending_review/archived 渲染分支在位） */
function validityClass(v: MemoryValidity): string {
  if (v === 'current') return 'badge-success'
  if (v === 'pending_review') return 'badge-warning'
  return 'badge-outline' // superseded / stale / expired / archived
}

function validityText(v: MemoryValidity): string {
  switch (v) {
    case 'current':
      return t('memory.validityCurrent')
    case 'pending_review':
      return t('memory.validityPendingReview')
    case 'superseded':
      return t('memory.validitySuperseded')
    case 'stale':
      return t('memory.validityStale')
    case 'expired':
      return t('memory.validityExpired')
    case 'archived':
      return t('memory.validityArchived')
  }
}

function categoryText(category: MemoryItem['category']): string {
  return t(`memory.category${category.charAt(0).toUpperCase()}${category.slice(1)}`)
}

function originText(origin: MemoryItem['origin']): string {
  switch (origin) {
    case 'explicit':
      return t('memory.originExplicit')
    case 'extracted':
      return t('memory.originExtracted')
    case 'user_manual':
      return t('memory.originUserManual')
    case 'user_edit':
      return t('memory.originUserEdit')
  }
}

/** 数值弱化元数据格式（0~1 两位小数去尾零——照稿「重要度 1.0/0.85」形态） */
function num(v: number | null): string {
  if (v === null) return '—'
  return Number.isInteger(v) ? String(v) : String(Number(v.toFixed(2)))
}

function originBadgeClass(origin: MemoryItem['origin']): string {
  // 显式指令=accent（设计稿「显式指令」badge-accent 形态）、其余灰 outline
  return origin === 'explicit' ? 'badge-accent' : 'badge-outline'
}

const isDim = computed(() => ['superseded', 'stale', 'archived'].includes(props.item.validity))
const hasSource = computed(() => props.item.thread_id !== null && props.item.turn_id !== null)
</script>

<template>
  <li class="mem-card" :class="{ 'is-dim': isDim }" :data-testid="`memory-item-${item.memory_id}`">
    <div class="mem-top">
      <span class="badge badge-outline">{{ categoryText(item.category) }}</span>
      <span class="badge" :class="originBadgeClass(item.origin)">{{ originText(item.origin) }}</span>
      <span class="badge" :class="validityClass(item.validity)">
        <span
          v-if="item.validity === 'current' || item.validity === 'pending_review'"
          class="dot"
          :class="item.validity === 'current' ? 'dot-success' : 'dot-warning'"
          aria-hidden="true"
        ></span>
        {{ validityText(item.validity) }}
      </span>
    </div>
    <p class="mem-text">{{ safeText }}</p>
    <div class="mem-meta">
      <span>{{ $t('memory.metaImportance', { n: num(item.importance) }) }} · {{ $t('memory.metaConfidence', { n: num(item.confidence) }) }}</span>
      <span class="sep">·</span>
      <span>{{ $t('memory.metaHits', { n: item.usage_count }) }}</span>
      <span class="sep">·</span>
      <span>{{ $t('memory.metaUpdated', { date: item.updated_at.slice(0, 10) }) }}</span>
    </div>
    <div v-if="hasSource" class="mem-foot">
      <RouterLink
        class="mem-src"
        :to="`/thread/${item.thread_id}`"
        :data-testid="`memory-src-link`"
        :title="$t('memory.sourceThread')"
      >
        <UiIcon name="i-chat" size="sm" />{{ $t('memory.sourceThread') }}
      </RouterLink>
    </div>
    <!-- P1 行级操作（批次 5；确认弹窗/写动作编排归 MemoryView，本组件仅 emit） -->
    <div class="mem-actions">
      <button
        type="button"
        class="icon-btn row-action"
        data-testid="memory-row-edit"
        :aria-label="$t('memory.edit')"
        :title="$t('memory.edit')"
        :disabled="editDisabled === true"
        @click="emit('edit', item)"
      >
        <UiIcon name="i-pencil" size="sm" />
      </button>
      <button
        type="button"
        class="icon-btn row-action is-danger"
        data-testid="memory-row-delete"
        :aria-label="$t('memory.delete')"
        :title="$t('memory.delete')"
        @click="emit('remove', item)"
      >
        <UiIcon name="i-trash" size="sm" />
      </button>
      <button
        v-if="restorable"
        type="button"
        class="icon-btn row-action"
        data-testid="memory-row-restore"
        :aria-label="$t('memory.restore')"
        :title="$t('memory.restore')"
        @click="emit('restore', item)"
      >
        <UiIcon name="i-refresh" size="sm" />
      </button>
    </div>
  </li>
</template>

<style scoped>
/* 条目只读卡（设计稿 07 §⑥ mem-card 形态照稿；M5 形态 = 无编辑/删除操作钮） */
.mem-card {
  list-style: none;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  padding: var(--space-4) var(--space-5);
  transition:
    background var(--duration-fast) var(--ease-out),
    border-color var(--duration-fast) var(--ease-out);
}
.mem-card:hover {
  background: var(--color-surface-hover);
  border-color: var(--color-border-strong);
}
.mem-card.is-dim {
  opacity: 0.62;
}
.mem-card.is-dim:hover {
  opacity: 1;
}
.mem-top {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-wrap: wrap;
}
.mem-text {
  margin-top: var(--space-2);
  font-size: var(--text-md);
  line-height: var(--text-md--lh, 1.7);
  color: var(--color-text-primary);
  overflow-wrap: anywhere;
}
.mem-meta {
  margin-top: var(--space-3);
  display: flex;
  align-items: center;
  gap: var(--space-2) var(--space-4);
  flex-wrap: wrap;
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  font-variant-numeric: tabular-nums;
}
.mem-meta .sep {
  color: var(--color-text-faint);
}
.mem-foot {
  margin-top: var(--space-3);
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-wrap: wrap;
}
.mem-src {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--color-text-tertiary);
  font-size: var(--text-xs);
}
a.mem-src:hover {
  color: var(--color-accent);
}
.dot {
  display: inline-block;
  width: 6px;
  height: 6px;
  border-radius: var(--radius-full);
  margin-right: 4px;
  vertical-align: 1px;
}
/* P1 行级操作钮（设计稿 .mem-actions 照稿；icon-btn=tokens 全局类） */
.mem-actions {
  margin-top: var(--space-3);
  display: flex;
  align-items: center;
  gap: var(--space-1);
}
.row-action.is-danger:hover {
  color: var(--color-danger);
}
</style>
