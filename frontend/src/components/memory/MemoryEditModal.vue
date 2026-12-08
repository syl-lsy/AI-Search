<script setup lang="ts">
/**
 * MemoryEditModal — 记忆手工添加/编辑两用弹窗（frontend-api.md §5 Memory 管理面 P1 组件族
 * v1.52；设计稿 07 ovl-add/ovl-edit 照稿——同字段形态（正文 + category 七 chip）双模式复用）。
 *
 * 数据面：提交经 emit submit({text, category}) 由 MemoryView 调 memoryStore.addItem（§4.5，
 * origin=user_manual、confidence=1.0）或 editItem（§4.6，origin→user_edit、重嵌入自动执行）；
 * 错误（400001 PII 直拒/校验、403001、404001）由视图 toast 分支承接——弹窗保留可改后重试
 * （本组件不关自己）。
 * 前端先校验（400001 服务端兜底）：text 1~500 字符（trim 后非空 + maxlength 硬帽）、
 * category 七值枚举（api.d.ts MemoryCategory）。
 * 壳复用 ThreadModal（§5 通用小件，dialog 角色——非不可逆危险确认）；关闭三通道（Esc/遮罩/×）
 * emit close，提交在途（submitting）冻结提交钮防连点。
 */
import { computed, ref, watch } from 'vue'

import UiIcon from '@/components/icons/UiIcon.vue'
import ThreadModal from '@/components/threads/ThreadModal.vue'
import type { MemoryCategory } from '@/types/api'

const props = defineProps<{
  open: boolean
  /** create=手工添加（§4.5）/ edit=编辑（§4.6）——标题与提示词条分域 */
  mode: 'create' | 'edit'
  /** edit 模式预填（§4.6 既有正文） */
  initialText?: string
  /** edit 模式预填分类；create 缺省 fact（设计稿 add 弹窗「事实」active 形态） */
  initialCategory?: MemoryCategory
  /** 提交在途（视图 store 写请求未决）——提交钮冻结 */
  submitting?: boolean
}>()

const emit = defineEmits<{
  close: []
  submit: [payload: { text: string; category: MemoryCategory }]
}>()

/** §4.5 category 七值枚举（api.d.ts MemoryCategory 镜像；chip 行照稿顺序） */
const CATEGORIES: MemoryCategory[] = ['style', 'source', 'language', 'region', 'interest', 'fact', 'other']

/** text 契约上限（§4.5：1~500 字符；前端硬帽=服务端 400001 前置，非本地新增契约） */
const TEXT_MAX = 500

const text = ref('')
const category = ref<MemoryCategory>('fact')

/** open 时按模式初始化草稿（每次打开重置——关闭即弃，PII 半成品不驻留） */
watch(
  () => props.open,
  (open) => {
    if (!open) return
    text.value = props.initialText ?? ''
    category.value = props.initialCategory ?? 'fact'
  },
  { immediate: true },
)

const trimmed = computed(() => text.value.trim())
/** 前端先校验：trim 非空 + ≤500（maxlength 属性双保险） */
const canSubmit = computed(() => trimmed.value.length > 0 && trimmed.value.length <= TEXT_MAX)

function pickCategory(next: MemoryCategory): void {
  category.value = next
}

function onSubmit(): void {
  if (!canSubmit.value || props.submitting === true) return
  emit('submit', { text: trimmed.value, category: category.value })
}
</script>

<template>
  <ThreadModal
    :open="open"
    :title="mode === 'create' ? $t('memory.addTitle') : $t('memory.editTitle')"
    role="dialog"
    @close="emit('close')"
  >
    <div data-testid="memory-edit-modal">
      <label class="field-label" for="memory-edit-textarea">{{ $t('memory.textLabel') }}（1~{{ TEXT_MAX }}）</label>
      <textarea
        id="memory-edit-textarea"
        v-model="text"
        class="edit-ta"
        data-testid="memory-edit-textarea"
        :maxlength="TEXT_MAX"
        :placeholder="$t('memory.addPlaceholder')"
      ></textarea>
      <div class="ta-counter">{{ text.length }} / {{ TEXT_MAX }}</div>

      <div class="field-label">{{ $t('memory.categoryLabel') }}</div>
      <div class="chip-row" role="radiogroup" :aria-label="$t('memory.categoryLabel')">
        <button
          v-for="c in CATEGORIES"
          :key="c"
          type="button"
          class="chip"
          :class="{ active: category === c }"
          :data-testid="`memory-edit-category-${c}`"
          :aria-pressed="category === c"
          @click="pickCategory(c)"
        >
          {{ $t(`memory.category${c.charAt(0).toUpperCase()}${c.slice(1)}`) }}
        </button>
      </div>

      <p class="edit-note">
        <UiIcon name="i-shield" size="sm" />
        {{ mode === 'create' ? $t('memory.addHint') : $t('memory.editHint') }}
      </p>

      <div class="edit-foot">
        <button
          type="button"
          class="btn btn-bordered btn-sm"
          data-testid="memory-edit-cancel"
          @click="emit('close')"
        >
          {{ $t('common.cancel') }}
        </button>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          data-testid="memory-edit-submit"
          :disabled="!canSubmit || submitting === true"
          @click="onSubmit"
        >
          <UiIcon v-if="submitting === true" name="i-refresh" size="sm" class="spin" />
          {{ mode === 'create' ? $t('memory.addSubmit') : $t('memory.editSubmit') }}
        </button>
      </div>
    </div>
  </ThreadModal>
</template>

<style scoped>
.field-label {
  display: block;
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  margin-bottom: var(--space-1);
}
.edit-ta {
  width: 100%;
  min-height: 88px;
  resize: vertical;
  background: var(--color-surface-active);
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-md);
  padding: var(--space-2) var(--space-3);
  color: var(--color-text-primary);
  font-size: var(--text-sm);
  line-height: 1.6;
}
.edit-ta:focus {
  outline: none;
  border-color: var(--color-accent);
}
.ta-counter {
  margin-top: 2px;
  text-align: right;
  font-size: var(--text-xs);
  color: var(--color-text-faint);
  font-variant-numeric: tabular-nums;
}
.chip-row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-bottom: var(--space-3);
}
.edit-note {
  display: flex;
  align-items: flex-start;
  gap: var(--space-2);
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  line-height: 1.6;
  margin-bottom: var(--space-3);
}
.edit-note svg {
  flex: none;
  margin-top: 2px;
}
.edit-foot {
  display: flex;
  justify-content: flex-end;
  gap: var(--space-2);
}
.spin {
  animation: mem-spin 0.9s linear infinite;
}
@keyframes mem-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
