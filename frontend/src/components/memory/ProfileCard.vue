<script setup lang="ts">
/**
 * ProfileCard — 个人画像卡（frontend-api.md §5 MemoryView 行 v1.51 P0 ②）。
 * P0 空态两分支照稿（A16 GWT#3 判据 = settings.profile_enabled × profile.markdown 是否为空）：
 *  - profile_enabled=false → 未开启引导态（badge「未开启 · 默认关」+ profileLocked 引导文案
 *    + 「开启画像」钮 = PUT settings {profile_enabled:true}，D4 采纳形态；画像未开启时
 *    编辑接口 403001「画像功能未开启」语义注——P0 无编辑入口，引导态仅经 settings 开关）；
 *  - profile_enabled=true ∧ markdown 空 → 已开启未生成态（「画像尚未生成」，REQ-033）；
 *  - markdown 非空（防御形态/P1 数据域）→ 只读渲染画像内容：markdown-it+DOMPurify 净化管道
 *    （与答案渲染同源卫生链——红线「profile 文本渲染一律过 DOMPurify」，禁 v-html 原文注入）。
 * P0 零编辑入口（A16 GWT#4 只读约束）；P1 编辑态已落（f12 清偿 2026-12-10）：已开启分支卡头
 * 编辑钮 emit edit → MemoryView 编排 ProfileEditModal（同域弹窗，提交走 store.saveProfile
 * §4.11）；未开启引导态无编辑钮（引导仅经开启 CTA——403001「画像功能未开启」为竞态防御分支，
 * 由视图 toast 分支承接）。编辑钮 403001 门控投影（§4.11 有 403001——memory_enabled=false
 * 禁用，添加钮/裁决钮同款先例）经 editDisabled prop 注入。
 */
import { computed } from 'vue'

import UiIcon from '@/components/icons/UiIcon.vue'
import { renderPlainMarkdown } from '@/components/markdown/renderer'
import type { MemoryProfile } from '@/types/api'

const props = defineProps<{
  profileEnabled: boolean
  profile: MemoryProfile | null
  /** §4.11 403001 门控投影（memory_enabled=false → 编辑钮禁用；settings 未加载不预判禁用） */
  editDisabled?: boolean
}>()

const emit = defineEmits<{ enable: []; edit: [] }>()

const hasContent = computed(() => (props.profile?.markdown ?? '').trim() !== '')

/** 画像内容净化渲染（renderPlainMarkdown：markdown-it + DOMPurify 收窄白名单、无 img 无 a——
 * thinking 通道同源卫生链；红线「profile 文本渲染一律过 DOMPurify」） */
const sanitizedHtml = computed(() => (hasContent.value ? renderPlainMarkdown(props.profile?.markdown ?? '').html : ''))
</script>

<template>
  <div class="profile-card" :data-testid="`memory-profile-card`">
    <span class="profile-ico"><UiIcon :name="hasContent ? 'i-spark' : 'i-clock'" /></span>
    <div class="profile-txt">
      <div class="profile-head">
        <h3>
          {{ $t('memory.sectionProfile') }}
          <span v-if="!profileEnabled" class="badge badge-outline">{{ $t('memory.profileBadgeOff') }}</span>
          <span v-else-if="!hasContent" class="badge badge-outline">{{ $t('memory.profileBadgeEmpty') }}</span>
        </h3>
        <!-- P1 编辑入口（§4.11——设计稿线框③ [编辑]* 形态；仅已开启分支，未开启态引导经开启 CTA） -->
        <button
          v-if="profileEnabled"
          type="button"
          class="btn btn-bordered btn-sm profile-edit"
          data-testid="profile-edit-cta"
          :aria-label="$t('memory.profileEdit')"
          :disabled="editDisabled === true"
          @click="emit('edit')"
        >
          <UiIcon name="i-pencil" size="sm" />{{ $t('memory.profileEdit') }}
        </button>
      </div>

      <!-- 分支一：未开启引导态（D4 采纳；「开启画像」钮 = settings PUT {profile_enabled:true}） -->
      <template v-if="!profileEnabled">
        <p class="profile-body">{{ $t('memory.profileLocked') }}</p>
        <div class="profile-cta">
          <button type="button" class="btn btn-accent btn-sm" data-testid="profile-enable-cta" @click="emit('enable')">
            <UiIcon name="i-spark" size="sm" />{{ $t('memory.profileEnableCta') }}
          </button>
        </div>
      </template>

      <!-- 分支二：已开启未生成（REQ-033「将随使用逐步生成」空态） -->
      <template v-else-if="!hasContent">
        <p class="profile-body">{{ $t('memory.profileEmpty') }}</p>
        <p class="note">{{ $t('memory.profileEmptyHint') }}</p>
      </template>

      <!-- 防御形态/P1 数据域：已有内容只读渲染（DOMPurify 净化管道；编辑经卡头编辑钮→ProfileEditModal） -->
      <template v-else>
        <div class="profile-content" data-testid="profile-content" v-html="sanitizedHtml"></div>
      </template>
    </div>
  </div>
</template>

<style scoped>
/* profile 卡（设计稿 07 §③.profile-card 形态照稿） */
.profile-card {
  display: flex;
  gap: var(--space-4);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  padding: var(--space-5);
}
.profile-ico {
  width: 44px;
  height: 44px;
  flex: none;
  border-radius: var(--radius-md);
  display: grid;
  place-items: center;
  background: var(--color-surface-active);
  color: var(--color-text-tertiary);
}
.profile-txt {
  flex: 1;
  min-width: 0;
}
.profile-txt h3 {
  font-size: var(--text-base);
  font-weight: var(--weight-medium);
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-wrap: wrap;
}
/* 卡头行（标题+徽标 | 编辑钮靠右——设计稿线框③ [编辑]* 形态；窄屏换行） */
.profile-head {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-wrap: wrap;
}
.profile-head h3 {
  flex: 1;
  min-width: 0;
}
.profile-edit {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
}
.profile-body {
  margin-top: var(--space-2);
  font-size: var(--text-base);
  color: var(--color-text-secondary);
  line-height: 1.7;
}
.profile-cta {
  margin-top: var(--space-3);
  display: flex;
  align-items: center;
  gap: var(--space-3);
  flex-wrap: wrap;
}
.note {
  margin-top: var(--space-2);
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  line-height: 1.6;
}
.profile-content {
  margin-top: var(--space-2);
  font-size: var(--text-base);
  color: var(--color-text-secondary);
  line-height: 1.7;
}
@media (max-width: 720px) {
  .profile-card {
    flex-direction: column;
  }
}
</style>
