<script setup lang="ts">
/**
 * ProfileEditModal — 个人画像编辑弹窗（memory-api.md §4.11 PUT profile ≤2000；frontend-api.md
 * §5 MemoryView 行 v1.51「P1 编辑态归 MemoryEditModal 同域」的同域落地承载——f12 清偿
 * 2026-12-10，批次 5/6 均未落位的缺口补齐）。
 *
 * 数据面：提交经 emit submit({markdown}) 由 MemoryView 调 memoryStore.saveProfile（§4.11，
 * 响应权威回写 store.profile——卡片即时更新）；错误（400001 PII 直拒/长度校验、403001
 * 双语义=画像未开启/总开关关闭）由视图按契约 message 分支 toast 承接——弹窗保留可改后重试
 * （本组件不关自己，MemoryEditModal 同款形态）。
 * 前端先校验（服务端 DTO 兜底）：markdown trim 后 ≤2000 字符（maxlength 硬帽双保险）；
 * **空（含纯空白）=清空画像，不受双开关限制**（§4.11 v1.6——空值合法，提交钮不因空禁用）。
 * 壳复用 ThreadModal（§5 通用小件，dialog 角色）；关闭三通道（Esc/遮罩/×）emit close，
 * 提交在途（submitting）冻结提交钮防连点。
 */
import { computed, ref, watch } from 'vue'

import UiIcon from '@/components/icons/UiIcon.vue'
import ThreadModal from '@/components/threads/ThreadModal.vue'

const props = defineProps<{
  open: boolean
  /** 打开时预填（§4.10 既有 markdown；''=空态手写/清空后形态） */
  initialMarkdown?: string
  /** 提交在途（视图 store 写请求未决）——提交钮冻结 */
  submitting?: boolean
}>()

const emit = defineEmits<{
  close: []
  submit: [payload: { markdown: string }]
}>()

/** §4.11 契约上限（≤2000 字符；前端硬帽=服务端 400001 前置，非本地新增契约） */
const MARKDOWN_MAX = 2000

const markdown = ref('')

/** open 时按预填初始化草稿（每次打开重置——关闭即弃，PII 半成品不驻留；MemoryEditModal 同款） */
watch(
  () => props.open,
  (open) => {
    if (!open) return
    markdown.value = props.initialMarkdown ?? ''
  },
  { immediate: true },
)

const trimmed = computed(() => markdown.value.trim())
/** 前端先校验：≤2000（maxlength 双保险）；**空值合法=清空画像**（§4.11 v1.6，不受开关限制） */
const canSubmit = computed(() => trimmed.value.length <= MARKDOWN_MAX)

function onSubmit(): void {
  if (!canSubmit.value || props.submitting === true) return
  emit('submit', { markdown: trimmed.value })
}
</script>

<template>
  <ThreadModal :open="open" :title="$t('memory.profileEditTitle')" role="dialog" @close="emit('close')">
    <div data-testid="profile-edit-modal">
      <label class="field-label" for="profile-edit-textarea">{{ $t('memory.profileEditLabel') }}（≤{{ MARKDOWN_MAX }}）</label>
      <textarea
        id="profile-edit-textarea"
        v-model="markdown"
        class="edit-ta"
        data-testid="profile-edit-textarea"
        :maxlength="MARKDOWN_MAX"
        :placeholder="$t('memory.profileEditPlaceholder')"
      ></textarea>
      <div class="ta-counter">{{ markdown.length }} / {{ MARKDOWN_MAX }}</div>

      <p class="edit-note">
        <UiIcon name="i-shield" size="sm" />
        {{ $t('memory.profileEditHint') }}
      </p>

      <div class="edit-foot">
        <button
          type="button"
          class="btn btn-bordered btn-sm"
          data-testid="profile-edit-cancel"
          @click="emit('close')"
        >
          {{ $t('common.cancel') }}
        </button>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          data-testid="profile-edit-submit"
          :disabled="!canSubmit || submitting === true"
          @click="onSubmit"
        >
          <UiIcon v-if="submitting === true" name="i-refresh" size="sm" class="spin" />
          {{ $t('memory.editSubmit') }}
        </button>
      </div>
    </div>
  </ThreadModal>
</template>

<style scoped>
/* 字段/textarea/计数器/脚注/按钮行（MemoryEditModal 同域同形——shell/字号/间距全 tokens） */
.field-label {
  display: block;
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  margin-bottom: var(--space-1);
}
.edit-ta {
  width: 100%;
  min-height: 120px;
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
  animation: profile-spin 0.9s linear infinite;
}
@keyframes profile-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
