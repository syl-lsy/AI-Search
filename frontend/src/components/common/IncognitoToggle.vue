<script setup lang="ts">
/**
 * IncognitoToggle — 顶栏无痕常驻开关（frontend-api.md §5 v1.3 行：prefsStore.incognito +
 * toggleIncognito()；激活态高亮；REQ-036「明确提示」的入口侧载体；MQ-9/D11 顶栏常驻 toggle
 * 采纳形态）。切换即时持久化（localStorage `ai-search.incognito`）、对下一轮生效（进行中
 * 轮次不受影响——§2）；提交体注入归 turnStore（prefsStore 统一注入，禁止组件散拼）。
 */
import { useI18n } from 'vue-i18n'

import UiIcon from '@/components/icons/UiIcon.vue'
import { usePrefsStore } from '@/stores/prefs'

const prefs = usePrefsStore()
const { t } = useI18n()

function onToggle(): void {
  prefs.toggleIncognito()
}
</script>

<template>
  <button
    type="button"
    class="ink-toggle"
    :class="{ on: prefs.incognito }"
    role="switch"
    :aria-checked="prefs.incognito ? 'true' : 'false'"
    :aria-label="t('incognito.toggle')"
    :title="t('incognito.toggleHint')"
    data-testid="incognito-toggle"
    @click="onToggle"
  >
    <UiIcon name="i-eye-off" size="sm" />
    <span class="ink-label">{{ t('incognito.toggle') }}</span>
  </button>
</template>

<style scoped>
/* 顶栏无痕开关（设计稿 07 §① .ink-toggle 形态照稿） */
.ink-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: var(--hit-min);
  padding: 0 var(--space-3);
  border-radius: var(--radius-full);
  color: var(--color-text-secondary);
  font-size: var(--text-sm);
  transition: all var(--duration-fast) var(--ease-out);
}
.ink-toggle:hover {
  background: var(--color-surface-ghost);
  color: var(--color-text-primary);
}
.ink-toggle.on {
  background: var(--color-accent-bg);
  color: var(--color-accent);
}
@media (max-width: 1080px) {
  .ink-label {
    display: none;
  }
}
</style>
