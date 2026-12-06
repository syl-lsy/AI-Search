<script setup lang="ts">
/**
 * IncognitoTurnBanner — 轮次级无痕提示条（frontend-api.md §5 v1.3 行：turn.incognito
 * 〔发起时 prefsStore + 2.5 对账双源〕为 true 时该轮答案区顶部显示；契约钉文案「本轮无痕：
 * 未使用也未写入个人记忆」；回看态同渲染；设计稿 07 状态板 C-2 形态照稿）。
 */
import { useI18n } from 'vue-i18n'

import UiIcon from '@/components/icons/UiIcon.vue'

defineProps<{ incognito: boolean }>()

const { t } = useI18n()
</script>

<template>
  <div v-if="incognito" class="turn-banner" role="status" data-testid="incognito-turn-banner">
    <UiIcon name="i-eye-off" size="sm" />
    {{ t('incognito.turnBanner') }}
  </div>
</template>

<style scoped>
/* 轮次条（设计稿 07 .turn-banner 形态照稿：accent 淡底圆角条、答案区顶部） */
.turn-banner {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  background: var(--color-accent-bg);
  border-radius: var(--radius-md);
  padding: var(--space-2) var(--space-3);
  margin-bottom: var(--space-4);
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
  color: var(--color-accent);
}
</style>
