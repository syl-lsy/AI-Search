<script setup lang="ts">
/**
 * SearchCard — 提问输入卡（frontend-api.md §5 SearchCard/ModeChips/SubmitFab 行；设计稿三处复用：
 * 首页大卡 / 历史页内嵌 / 答案页追问框）。
 *
 * - Enter 提交（Shift+Enter 换行；IME 组合中的 Enter 不劫持）；submit fab 空输入禁用；
 * - streaming=true（运行中轮）：提交钮变「停止」（§2：onConflict null/reject 现状；M1 最小实现
 *   不携带字段即 reject——非 reject 模式选择器留位）→ emit('cancel')；
 * - 附图双入口（M4 批次 3 REQ-025，frontend-api.md §5 v1.47；规格 §5）：attach 按钮开文件选择
 *   + textarea paste 监听（extractImagesFromClipboard 纯函数解析）；压缩（compressImage ≤1MB
 *   data URL）后经 v-model:images 上抛——**父页面持有状态**（HomeView 大卡/AnswerView 追问框/
 *   Threads 内嵌三处同组件自动生效）；缩略条 ≤3 张预览可移除（data-testid="attach-thumb"）；
 *   双硬帽=MIME 四值白名单 + 单张原始文件 ≤5MB + 每轮 ≤3 张，越界 toast（i18n vision.*）；
 *   query 仍必填（契约 1~2000 字符）——canSubmit 判定不变；
 * - 语音为后续留位（disabled 占位，不挂事件）；
 * - 修复项④（2026-11-14）：a) 焦点反馈落在整卡（textarea 自身无全局 focus 绿环，
 *   :focus-within → tokens accent 描边）；b) fluid prop = 根元素对齐 --layout-searchcard-w
 *   （首页大卡与推荐面板同宽，默认 false 不影响追问卡/历史页内嵌）；
 *   c) 整卡可点——点击空白区聚焦 textarea（目标为 button/textarea/input/select/a 时不劫持）；
 * - 首页输入推荐面板（REQ-047 / HomeSuggestions）经 suggestions 插槽落位（卡片根
 *   position: relative 为面板包含块）。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import UiIcon from '@/components/icons/UiIcon.vue'
import UiTooltip from '@/components/common/UiTooltip.vue'
import ModelSelect from '@/components/search/ModelSelect.vue'
import { MAX_ATTACH_BYTES, MAX_ATTACH_IMAGES, isAcceptedImageMime } from '@/constants/imageAttach'
import { toast } from '@/composables/toast'
import { extractImagesFromClipboard } from '@/utils/clipboardImages'
import { compressImage } from '@/utils/compressImage'
import type { AskMode } from '@/types/api'

const props = withDefaults(
  defineProps<{
    modelValue: string
    mode: AskMode
    /** 运行中轮 = true：提交钮变停止（追问框场景） */
    streaming?: boolean
    placeholder?: string
    compact?: boolean
    /** 根元素对齐 --layout-searchcard-w（首页大卡与推荐面板同宽；默认 false） */
    fluid?: boolean
    /** 推荐面板展开态（HomeView 传入，根元素 aria-expanded 语义） */
    suggestOpen?: boolean
    /** 附图压缩 data URL 列表（v-model:images；父页面持有状态，≤3 张×≤1MB/张） */
    images?: string[]
  }>(),
  { fluid: false, suggestOpen: false, images: () => [] },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
  'update:mode': [mode: AskMode]
  'update:images': [images: string[]]
  submit: []
  cancel: []
  focus: []
  blur: []
  escape: []
}>()

const { t } = useI18n()

const canSubmit = computed(() => props.modelValue.trim().length > 0)

const taEl = ref<HTMLTextAreaElement | null>(null)
const fileEl = ref<HTMLInputElement | null>(null)

/** 父组件聚焦入口（REQ-055「编辑查询」预填追问框后聚焦——A39：预填不提交） */
function focus(): void {
  taEl.value?.focus()
}

defineExpose({ focus })

function onInput(e: Event): void {
  emit('update:modelValue', (e.target as HTMLTextAreaElement).value)
}

function onKeydown(e: KeyboardEvent): void {
  if (e.key !== 'Enter' || e.shiftKey) return
  // IME 组合中的 Enter 不劫持（isComposing + keyCode 229 双口径，设计稿页尾 JS 同款）
  if (e.isComposing || e.keyCode === 229) return
  if (props.streaming) return
  e.preventDefault()
  if (canSubmit.value) emit('submit')
}

/** 整卡可点（修复项④c）：目标为交互元素（button/textarea/input/select/a）时不劫持焦点 */
function onCardClick(e: MouseEvent): void {
  const target = e.target
  if (!(target instanceof Element)) return
  if (target.closest('button, textarea, input, select, a')) return
  taEl.value?.focus()
}

/* ---------- 附图双入口（M4 批次 3 REQ-025） ---------- */

function onAttachClick(): void {
  fileEl.value?.click()
}

/**
 * 文件选择入口（hidden input change）：原始文件面双硬帽前置过滤（MIME 四值 + ≤5MB）→
 * 逐张压缩（compressImage ≤1MB data URL）→ v-model:images 上抛（父页面持有状态）。
 */
async function onFileChange(e: Event): Promise<void> {
  const input = e.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = '' // 复位：同一文件可再次选择
  await addImages(files)
}

/**
 * 粘贴入口（textarea paste）：extractImagesFromClipboard 纯函数解析（MIME 过滤+3 张帽）；
 * 仅命中图片时 preventDefault（纯文本粘贴照常默认插入），再走与文件选择同一 addImages 通道。
 */
function onPaste(e: ClipboardEvent): void {
  const items = e.clipboardData?.items
  if (!items) return
  const files = extractImagesFromClipboard(items)
  if (files.length === 0) return
  e.preventDefault()
  void addImages(files)
}

/** 并入校验 + 压缩 + 上抛（两入口共用通道；越界 toast 逐张判定，room 不足截断并提示） */
async function addImages(files: File[]): Promise<void> {
  const accepted: File[] = []
  for (const file of files) {
    if (!isAcceptedImageMime(file.type)) {
      toast(t('vision.unsupportedType'))
      continue
    }
    if (file.size > MAX_ATTACH_BYTES) {
      toast(t('vision.tooLarge'))
      continue
    }
    accepted.push(file)
  }
  if (accepted.length === 0) return
  const room = MAX_ATTACH_IMAGES - props.images.length
  if (room <= 0) {
    toast(t('vision.maxCount'))
    return
  }
  const capped = accepted.length > room
  for (const file of capped ? accepted.slice(0, room) : accepted) {
    const dataUrl = await compressImage(file)
    emit('update:images', [...props.images, dataUrl])
  }
  if (capped) toast(t('vision.maxCount'))
}

/** 缩略条移除（其余保序上抛） */
function removeImage(index: number): void {
  emit(
    'update:images',
    props.images.filter((_, i) => i !== index),
  )
}
</script>

<template>
  <div
    class="search-card"
    :class="{ compact, fluid }"
    data-testid="search-card"
    :aria-expanded="suggestOpen ? 'true' : 'false'"
    @click="onCardClick"
  >
    <textarea
      ref="taEl"
      :value="modelValue"
      rows="1"
      :placeholder="placeholder"
      :aria-label="placeholder"
      @input="onInput"
      @keydown="onKeydown"
      @focus="emit('focus')"
      @blur="emit('blur')"
      @keydown.esc="emit('escape')"
      @paste="onPaste"
    />
    <!-- 附图缩略条（M4 批次 3）：预览源=压缩后 data URL；预览可移除；≤3 张（双硬帽在 addImages 收口） -->
    <div v-if="images.length > 0" class="attach-strip" data-testid="attach-strip">
      <span v-for="(src, i) in images" :key="`${i}-${src.slice(-24)}`" class="attach-thumb" data-testid="attach-thumb">
        <img class="attach-thumb-img" :src="src" alt="" loading="lazy" />
        <button
          type="button"
          class="attach-remove"
          :aria-label="$t('vision.remove')"
          :title="$t('vision.remove')"
          data-testid="attach-remove"
          @click="removeImage(i)"
        >
          <UiIcon name="i-close" size="sm" />
        </button>
      </span>
    </div>
    <div class="search-tools">
      <UiTooltip :label="$t('vision.attach')">
        <button
          type="button"
          class="icon-btn attach-btn"
          :aria-label="$t('vision.attach')"
          data-testid="attach-btn"
          @click="onAttachClick"
        >
          <UiIcon name="i-attach" size="sm" />
        </button>
      </UiTooltip>
      <!-- hidden file input（M4 批次 3）：accept 四值软引导，硬帽在 addImages 前置过滤承担 -->
      <input
        ref="fileEl"
        type="file"
        class="attach-input"
        accept="image/png,image/jpeg,image/webp,image/gif"
        multiple
        tabindex="-1"
        aria-hidden="true"
        data-testid="attach-input"
        @change="onFileChange"
      />
      <button
        type="button"
        class="chip"
        :class="{ active: mode === 'fast' }"
        :aria-pressed="mode === 'fast' ? 'true' : 'false'"
        data-testid="mode-fast"
        @click="emit('update:mode', 'fast')"
      >
        <UiIcon name="i-zap" size="sm" />{{ $t('mode.fast') }}
      </button>
      <button
        type="button"
        class="chip"
        :class="{ active: mode === 'deep' }"
        :aria-pressed="mode === 'deep' ? 'true' : 'false'"
        data-testid="mode-deep"
        @click="emit('update:mode', 'deep')"
      >
        <UiIcon name="i-wave" size="sm" />{{ $t('mode.deep') }}
      </button>
      <div class="st-right">
        <span class="mode-sep" aria-hidden="true"></span>
        <ModelSelect />
        <UiTooltip v-if="streaming" :label="$t('answer.stop')">
          <button
            type="button"
            class="stop-btn"
            data-testid="stop-btn"
            @click="emit('cancel')"
          >
            <UiIcon name="i-stop" size="sm" />{{ $t('answer.stop') }}
          </button>
        </UiTooltip>
        <UiTooltip v-else :label="$t('common.submit')">
          <button
            type="button"
            class="submit-fab"
            :disabled="!canSubmit"
            :aria-label="$t('common.submit')"
            data-testid="submit-btn"
            @click="canSubmit && emit('submit')"
          >
            <UiIcon name="i-arrow-up" />
          </button>
        </UiTooltip>
      </div>
    </div>
    <!-- 首页输入推荐面板（REQ-047 / HomeSuggestions，M2 范围）留位：面板内嵌于卡片末位、
         随卡片流内展开（设计说明 §8.1），本批不实现——落位时在此追加，仅首页生效。 -->
    <slot name="suggestions" />
  </div>
</template>

<style scoped>
.search-card {
  position: relative; /* suggestions 插槽浮动面板（HomeSuggestions）的包含块 */
  background: var(--color-surface);
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
  padding: var(--space-4) var(--space-4) var(--space-3);
  transition: border-color var(--duration-base) var(--ease-out);
}
/* 焦点反馈落在整卡（修复项④a）：tokens accent 描边（替原 text-faint 灰） */
.search-card:focus-within {
  border-color: var(--color-accent-border);
}
/* 全局 :focus-visible 绿环（tokens.css shadow-focus）不再落在 textarea 上——焦点语义已上收整卡 */
.search-card textarea:focus-visible {
  box-shadow: none;
}
/* fluid（修复项④b）：根元素对齐 --layout-searchcard-w，与下方推荐面板同宽 */
.search-card.fluid {
  width: min(var(--layout-searchcard-w), 100%);
}
.search-card textarea {
  width: 100%;
  min-height: 56px;
  resize: none;
  background: none;
  border: 0;
  outline: none;
  font-size: var(--text-md);
  line-height: var(--text-md--lh);
  color: var(--color-text-primary);
}
.search-card.compact textarea {
  min-height: 44px;
  font-size: var(--text-md);
}
.search-card textarea::placeholder {
  color: var(--color-text-faint);
}
/* 附图缩略条（M4 批次 3）：tokens 面（§8.6 不自创样式）——56px 方图 + 圆角 + 边框 */
.attach-strip {
  display: flex;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}
.attach-thumb {
  position: relative;
  width: 56px;
  height: 56px;
  flex-shrink: 0;
}
.attach-thumb-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-border);
  display: block;
}
.attach-remove {
  position: absolute;
  top: -6px;
  right: -6px;
  width: 20px;
  height: 20px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--color-surface);
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-full);
  color: var(--color-text-tertiary);
  box-shadow: var(--shadow-card);
  transition: color var(--duration-fast) var(--ease-out), border-color var(--duration-fast) var(--ease-out);
}
.attach-remove:hover {
  color: var(--color-text-primary);
  border-color: var(--color-accent-border);
}
.search-tools {
  margin-top: var(--space-3);
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.search-tools .st-right {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.attach-btn {
  width: 32px;
  height: 32px;
}
.attach-btn:hover {
  color: var(--color-text-primary);
}
/* hidden file input（可访问性出流；点击入口 = attach 按钮 fileEl.click()） */
.attach-input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}
.mode-sep {
  width: 1px;
  height: 20px;
  background: var(--color-border);
  margin: 0 2px;
}
.stop-btn {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
  height: 36px;
  padding: 0 var(--space-4);
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-full);
  color: var(--color-text-primary);
  font-size: var(--text-sm);
}
.stop-btn:hover {
  background: var(--color-surface-hover);
}
</style>
