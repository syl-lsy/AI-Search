<script setup lang="ts">
/**
 * MemoryToggle — 开关区三卡通用开关卡（frontend-api.md §5 MemoryView 行 v1.51 P0 ①：
 * 「MemoryToggle 扩三卡——memory_enabled 总开关 / implicit_learning_enabled 后台自动学习 /
 * profile_enabled 个人画像〔v1.6 默认 false〕，每卡含 off 态行为预告文案〔设计稿 D2/D3 采纳形态〕」）。
 *
 * 三卡同构：head（icon + 标题 + 键名 kbd + 可选徽标）+ desc 一句人话语义 + hint（off 态预告）。
 * 开关本体 role=switch + aria-checked + 击触区 ≥44px（.sw 包裹，设计稿同款）；busy（在途）
 * 冻结防重入；视觉全走 tokens.css 既有变量（设计稿 D2 形态照稿）。
 */
import UiIcon from '@/components/icons/UiIcon.vue'

const props = defineProps<{
  /** 卡标题（i18n 文案经视图传入） */
  title: string
  /** 卡内一句人话语义 */
  desc: string
  /** off 态行为预告（设计稿 D3；profileOffHint=契约原文） */
  hint: string
  /** 开关现值 */
  modelValue: boolean
  /** 键名（kbd 展示；data-testid 后缀） */
  settingKey: 'memory_enabled' | 'implicit_learning_enabled' | 'profile_enabled'
  /** 头部 icon（sprite id） */
  icon: string
  /** icon dim 态（profile 卡缺省关的弱化形态，设计稿 .sw-ico.dim） */
  iconDim?: boolean
  /** 标题旁小徽标文案（profile 卡「默认关」badge-outline，可选） */
  badge?: string
  /** PUT 在途（switch 冻结） */
  busy?: boolean
}>()

const emit = defineEmits<{ toggle: [] }>()
</script>

<template>
  <div class="sw-card" :data-testid="`memory-toggle-${props.settingKey}`">
    <div class="sw-card-head">
      <span class="sw-ico" :class="{ dim: props.iconDim === true }"><UiIcon :name="props.icon" /></span>
      <h3>{{ props.title }}</h3>
      <span v-if="props.badge" class="badge badge-outline sw-badge">{{ props.badge }}</span>
      <span class="sw kbd-sw">
        <button
          type="button"
          class="tgl"
          role="switch"
          :aria-checked="props.modelValue ? 'true' : 'false'"
          :aria-label="props.title"
          :disabled="props.busy === true"
          @click="emit('toggle')"
        >
          <span class="tgl-knob" aria-hidden="true"></span>
        </button>
      </span>
    </div>
    <p class="sw-desc">{{ props.desc }}</p>
    <p class="sw-hint"><b>{{ $t('memory.hintPrefix') }}</b>{{ props.hint }}</p>
  </div>
</template>

<style scoped>
/* 开关卡（设计稿 07 §②.sw-card 形态照稿；色/间距/圆角全走 tokens 变量） */
.sw-card {
  flex: 1 1 260px;
  min-width: 260px;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  padding: var(--space-4) var(--space-5);
}
.sw-card-head {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}
.sw-ico {
  width: 36px;
  height: 36px;
  flex: none;
  border-radius: var(--radius-md);
  display: grid;
  place-items: center;
  background: var(--color-accent-bg);
  color: var(--color-accent);
}
.sw-ico.dim {
  background: var(--color-surface-active);
  color: var(--color-text-tertiary);
}
.sw-card-head h3 {
  flex: 1;
  min-width: 0;
  font-size: var(--text-base);
  font-weight: var(--weight-medium);
}
.sw-badge {
  flex: none;
}
/* 开关本体（role=switch 在 button 上；击触区经 .sw 包裹 ≥44px——设计稿同款） */
.kbd-sw {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: var(--hit-min);
  min-height: var(--hit-min);
  border-radius: var(--radius-full);
  flex: none;
}
.tgl {
  position: relative;
  display: inline-block;
  width: 40px;
  height: 22px;
  border-radius: var(--radius-full);
  background: var(--color-surface-active);
  border: 1px solid var(--color-border-strong);
  padding: 0;
  transition:
    background var(--duration-base) var(--ease-out),
    border-color var(--duration-base) var(--ease-out);
}
.tgl:hover {
  border-color: var(--color-accent-border);
}
.tgl-knob {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: var(--radius-full);
  background: var(--color-text-tertiary);
  transition:
    transform var(--duration-base) var(--ease-out),
    background var(--duration-base) var(--ease-out);
}
.tgl[aria-checked='true'] {
  background: var(--color-accent);
  border-color: transparent;
}
.tgl[aria-checked='true'] .tgl-knob {
  transform: translateX(18px);
  background: var(--color-text-primary);
}
.tgl[disabled] {
  opacity: 0.5;
  cursor: default;
}
.sw-desc {
  margin-top: var(--space-3);
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  line-height: var(--text-sm--lh, 1.55);
}
.sw-hint {
  margin-top: var(--space-2);
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  line-height: 1.6;
}
.sw-hint b {
  color: var(--color-text-secondary);
  font-weight: var(--weight-medium);
}
@media (max-width: 1080px) {
  .sw-card {
    flex: 1 1 100%;
  }
}
</style>
