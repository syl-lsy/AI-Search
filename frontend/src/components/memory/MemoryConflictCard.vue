<script setup lang="ts">
/**
 * MemoryConflictCard — 冲突审批卡（D9；frontend-api.md §5 Memory 管理面 P1 组件族 v1.52 增名
 * 组件行 + memory-api §4.16/§4.17 冻结形状消费面）。
 *
 * ADR-M5：HITL 冲突 = 异步管理面审批、非轮内弹窗——本卡为列表上方独立区块的条目卡（处理
 * 事项优先可见），交互语言对标 ApprovalSheet（选项 chips + note ≤500）但为管理面异步卡。
 * D8 四裁决 = 契约四值 new|old|both|dismiss（§4.17；both=判定非真冲突、两条均转 current）。
 * deadline 纯展示（7 天超时回落「时间新者优先」由服务端 sweeper 执行——前端零本地超时动作）。
 * 数据面：提交经 memoryStore.resolveConflict（§4.17）→ 成功 emit resolved 由视图重载 conflicts
 * + 刷新列表（「提交后本卡消失、列表即时刷新」）；失败 toast 服务端 message——卡保留可重试。
 * 安全面：text_head 为记忆语料（服务端截断 ≤80）——纯文本插值、禁 v-html（红线）。
 */
import { computed, ref, watch } from 'vue'

import UiIcon from '@/components/icons/UiIcon.vue'
import { normalizeError } from '@/api/client'
import { toast } from '@/composables/toast'
import { useMemoryStore } from '@/stores/memory'
import type { MemoryConflictItem, MemoryConflictVerdict } from '@/types/api'

const store = useMemoryStore()

/** §4.17 403001 门控投影：memory_enabled=false 时提交钮禁用（总开关关闭=裁决写入口禁用；
 * settings 未加载不预判禁用） */
const masterOff = computed(() => store.settings !== null && store.settings.memory_enabled === false)

const props = defineProps<{
  conflict: MemoryConflictItem
}>()

const emit = defineEmits<{
  resolved: []
}>()

/** §4.17 verdict 四值（契约枚举；D8 从契约呈现——任务书三值差异已钉） */
const VERDICTS: MemoryConflictVerdict[] = ['new', 'old', 'both', 'dismiss']

/** note 契约帽（≤500 字——随裁决留审计；前端 maxlength 硬帽，服务端 400001 兜底） */
const NOTE_MAX = 500

const verdict = ref<MemoryConflictVerdict>('new')
const note = ref('')
const submitting = ref(false)

/** 每张卡挂载即定缺省裁决（new=采用新条——时间新者优先的人工预选位） */
watch(
  () => props.conflict.memory_id,
  () => {
    verdict.value = 'new'
    note.value = ''
  },
  { immediate: true },
)

function pickVerdict(next: MemoryConflictVerdict): void {
  verdict.value = next
}

/** deadline 展示值（ISO → YYYY-MM-DD；纯展示零本地超时动作） */
const deadlineDate = computed(() => props.conflict.review.deadline.slice(0, 10))

async function onSubmit(): Promise<void> {
  if (submitting.value || masterOff.value) return
  submitting.value = true
  try {
    const trimmedNote = note.value.trim()
    await store.resolveConflict(
      props.conflict.memory_id,
      trimmedNote === '' ? { verdict: verdict.value } : { verdict: verdict.value, note: trimmedNote },
    )
    emit('resolved')
  } catch (error) {
    toast(normalizeError(error).message)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <article class="conflict-card" data-testid="memory-conflict-card">
    <div class="cf-head">
      <h3 class="cf-title">{{ $t('memory.conflictHeading') }}</h3>
      <span class="badge badge-warning">{{ $t('memory.validityPendingReview') }}</span>
      <span class="spacer"></span>
      <span class="cf-deadline">
        <UiIcon name="i-clock" size="sm" />
        {{ $t('memory.conflictDeadlineHint', { date: deadlineDate }) }}
      </span>
    </div>

    <div class="cf-body">
      <div class="cf-item is-new">
        <div class="cf-tag">
          <span class="badge badge-accent">{{ $t('memory.conflictNewBadge') }}</span>
        </div>
        <p class="cf-text">{{ conflict.text_head }}</p>
      </div>
      <div class="cf-vs">{{ $t('memory.conflictAgainst') }}</div>
      <div class="cf-item">
        <div class="cf-tag">
          <span class="badge badge-outline">{{ $t('memory.conflictOldBadge') }}</span>
        </div>
        <p class="cf-text">{{ conflict.against.text_head }}</p>
      </div>
    </div>

    <div class="cf-verdict" role="group" :aria-label="$t('memory.conflictGroupLabel')">
      <button
        v-for="v in VERDICTS"
        :key="v"
        type="button"
        class="chip"
        :class="{ active: verdict === v, 'is-danger': v === 'dismiss' }"
        :data-testid="`memory-conflict-verdict-${v}`"
        :aria-pressed="verdict === v"
        @click="pickVerdict(v)"
      >
        <UiIcon v-if="verdict === v" name="i-check" size="sm" />
        {{ $t(`memory.conflict${v.charAt(0).toUpperCase()}${v.slice(1)}`) }}
      </button>
    </div>

    <div class="cf-note-row">
      <textarea
        v-model="note"
        class="cf-note"
        data-testid="memory-conflict-note"
        :maxlength="NOTE_MAX"
        :placeholder="$t('memory.conflictNotePlaceholder')"
      ></textarea>
      <div class="cf-counter">{{ note.length }} / {{ NOTE_MAX }}</div>
    </div>

    <div class="cf-foot">
      <span class="cf-hint">{{ $t('memory.conflictFootHint') }}</span>
      <button
        type="button"
        class="btn btn-primary btn-sm"
        data-testid="memory-conflict-submit"
        :disabled="submitting || masterOff"
        @click="onSubmit"
      >
        <UiIcon v-if="submitting" name="i-refresh" size="sm" class="spin" />
        {{ $t('memory.conflictSubmit') }}
      </button>
    </div>
  </article>
</template>

<style scoped>
/* 冲突审批卡（设计稿 07 ④ .conflict-card 形态照稿） */
.conflict-card {
  background: var(--color-surface);
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-lg);
  padding: var(--space-4) var(--space-5);
}
.cf-head {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-wrap: wrap;
  margin-bottom: var(--space-3);
}
.cf-title {
  font-size: var(--text-base);
  font-weight: var(--weight-medium);
  color: var(--color-text-primary);
}
.spacer {
  flex: 1;
}
.cf-deadline {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--text-xs);
  color: var(--color-warning);
}
.cf-body {
  display: grid;
  gap: var(--space-2);
  margin-bottom: var(--space-3);
}
.cf-item {
  background: var(--color-surface-hover);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: var(--space-2) var(--space-3);
}
.cf-item.is-new {
  border-color: var(--color-accent-border);
}
.cf-tag {
  margin-bottom: var(--space-1);
}
.cf-text {
  font-size: var(--text-sm);
  line-height: 1.7;
  color: var(--color-text-primary);
  overflow-wrap: anywhere;
}
.cf-vs {
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  text-align: center;
}
.cf-verdict {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-bottom: var(--space-3);
}
.chip.is-danger {
  color: var(--color-danger);
}
.chip.is-danger.active {
  background: var(--color-danger-bg, rgba(229, 72, 77, 0.12));
  border-color: var(--color-danger);
}
.cf-note-row {
  margin-bottom: var(--space-3);
}
.cf-note {
  width: 100%;
  min-height: 60px;
  resize: vertical;
  background: var(--color-surface-active);
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-md);
  padding: var(--space-2) var(--space-3);
  color: var(--color-text-primary);
  font-size: var(--text-sm);
  line-height: 1.6;
}
.cf-note:focus {
  outline: none;
  border-color: var(--color-accent);
}
.cf-counter {
  margin-top: 2px;
  text-align: right;
  font-size: var(--text-xs);
  color: var(--color-text-faint);
  font-variant-numeric: tabular-nums;
}
.cf-foot {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}
.cf-hint {
  flex: 1;
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  line-height: 1.6;
}
.spin {
  animation: cf-spin 0.9s linear infinite;
}
@keyframes cf-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
