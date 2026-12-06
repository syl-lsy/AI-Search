<script setup lang="ts">
/**
 * IncognitoBanner — 全站无痕常驻提示条（frontend-api.md §5 v1.3 行：prefsStore.incognito 为
 * true 时常驻顶栏下方；REQ-036 契约钉文案「无痕模式已开启：新提问不使用也不写入个人记忆」；
 * memory-api §0a「无痕轮内显式记住被丢弃属预期行为，由常驻提示承担用户预期」的呈现载体）。
 */
import { useI18n } from 'vue-i18n'

import UiIcon from '@/components/icons/UiIcon.vue'
import { usePrefsStore } from '@/stores/prefs'

const prefs = usePrefsStore()
const { t } = useI18n()
</script>

<template>
  <div v-if="prefs.incognito" class="incognito-banner" role="status" data-testid="incognito-banner">
    <UiIcon name="i-eye-off" size="sm" />
    {{ t('incognito.banner') }}
  </div>
</template>

<style scoped>
/* 常驻条（设计稿 07 .incognito-banner 形态照稿；accent 淡底、底缘描边） */
.incognito-banner {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-6);
  background: var(--color-accent-bg);
  border-bottom: 1px solid var(--color-accent-border);
  color: var(--color-accent);
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
}
</style>
