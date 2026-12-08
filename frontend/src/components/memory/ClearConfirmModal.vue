<script setup lang="ts">
/**
 * ClearConfirmModal — 清空二次确认弹窗（frontend-api.md §5 Memory 管理面 P1 组件族 v1.52；
 * memory-api §4.8「前端需二次确认」——本弹窗即该二次确认；设计稿 ovl-clear 照稿：
 * scope 两档 radio（缺省 auto）+ alertdialog 危险确认）。
 *
 * 数据面：确认 emit confirm(scope) 由 MemoryView 调 memoryStore.clearAll（§4.8——**不受
 * memory_enabled 限制**，关闭后清空是合法高频操作）；scope=all 联动清空 profile（v1.6），
 * 警示文案钉「联动清空个人画像」；错误由视图 toast 服务端 message——弹窗保留。
 * 壳复用 ThreadModal（alertdialog 不可逆危险确认语义）；提交在途（submitting）冻结确认钮。
 */
import { ref, watch } from 'vue'

import ThreadModal from '@/components/threads/ThreadModal.vue'
import type { ClearMemoryRequest } from '@/types/api'

const props = defineProps<{
  open: boolean
  /** 确认在途（store.clearAll 未决）——确认钮冻结 */
  submitting?: boolean
}>()

const emit = defineEmits<{
  close: []
  confirm: [scope: ClearMemoryRequest['scope']]
}>()

/** scope 草稿：缺省 auto（设计稿 ovl-clear 第一档默认选中——保留显式/手工条目的低破坏档） */
const scope = ref<ClearMemoryRequest['scope']>('auto')

watch(
  () => props.open,
  (open) => {
    if (open) scope.value = 'auto'
  },
)

function onConfirm(): void {
  if (props.submitting === true) return
  emit('confirm', scope.value)
}
</script>

<template>
  <ThreadModal
    :open="open"
    :title="$t('memory.clear')"
    role="alertdialog"
    @close="emit('close')"
  >
    <div data-testid="memory-clear-modal">
      <p class="clear-warn">{{ $t('memory.clearConfirm') }}</p>

      <label class="radio-row" data-testid="memory-clear-scope-auto-row">
        <input
          v-model="scope"
          type="radio"
          name="memory-clear-scope"
          value="auto"
          data-testid="memory-clear-scope-auto"
        />
        <span>
          <span class="rt">{{ $t('memory.clearScopeAuto') }}</span>
          <span class="rd">{{ $t('memory.clearScopeAutoDesc') }}</span>
        </span>
      </label>
      <label class="radio-row" data-testid="memory-clear-scope-all-row">
        <input
          v-model="scope"
          type="radio"
          name="memory-clear-scope"
          value="all"
          data-testid="memory-clear-scope-all"
        />
        <span>
          <span class="rt">{{ $t('memory.clearScopeAll') }}</span>
          <span class="rd">{{ $t('memory.clearScopeAllDesc') }}</span>
        </span>
      </label>

      <div class="clear-foot">
        <button
          type="button"
          class="btn btn-bordered btn-sm"
          data-testid="memory-clear-cancel"
          @click="emit('close')"
        >
          {{ $t('common.cancel') }}
        </button>
        <button
          type="button"
          class="btn btn-danger btn-sm"
          data-testid="memory-clear-submit"
          :disabled="submitting === true"
          @click="onConfirm"
        >
          {{ $t('memory.clearSubmit') }}
        </button>
      </div>
    </div>
  </ThreadModal>
</template>

<style scoped>
.clear-warn {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  line-height: 1.7;
  margin-bottom: var(--space-3);
}
.radio-row {
  display: flex;
  align-items: flex-start;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  margin-bottom: var(--space-2);
  cursor: pointer;
}
.radio-row:hover {
  background: var(--color-surface-hover);
}
.radio-row input {
  margin-top: 3px;
  accent-color: var(--color-accent);
}
.rt {
  display: block;
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
  color: var(--color-text-primary);
}
.rd {
  display: block;
  margin-top: 2px;
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  line-height: 1.6;
}
.clear-foot {
  margin-top: var(--space-3);
  display: flex;
  justify-content: flex-end;
  gap: var(--space-2);
}
</style>
