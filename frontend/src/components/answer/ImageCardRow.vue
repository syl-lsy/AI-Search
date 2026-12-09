<script setup lang="ts">
/**
 * ImageCardRow — images 卡片行（frontend-api.md §5 ImageCardRow 行；REQ-004；设计稿 img-row）。
 *
 * - 无图不渲染区块（无空区块原则，父级 v-if + 组件内兜底）；
 * - 渲染前协议白名单校验 ^https?://（§2）；单图加载失败 onerror 静默隐藏该卡；
 * - 链接分级口径（PRD A6 / M1 验收）：有合法来源页跳来源页（完整形态）；仅 url 键（M1 池条目形态）
 *   或 source_url 不合法时回落原图直链——卡片始终可点击打开原图，不渲染逐条来源页链接；
 * - 条目键可省（api.md §7.2 v1.12）：无 title 不渲染标题占位、
 *   无 width/height 不按宽高预留布局（frontend-api.md §3 images 行 v1.13 口径）。
 *
 * 【v1.54 增（KB 图片管线批 4，REQ-072/A58）origin 二分支（§3 images 行 v1.54）】：
 * - 缺省（web 图）分支逐字节现状——外链可点、协议白名单、失败静默隐藏（上方既有口径零回归）；
 * - origin:"kb" 分支：src = 同源相对 URL 直用（isKbImageUrl 形态守卫 + 拼 API_BASE_URL 惯例，
 *   api/kb.ts 唯一出口）；**不开外链**（无 href/target/rel、零下载钮），点击 emit open
 *   （TurnBlock/AnswerView 承接：定位高亮来源卡 + 打开溯源下钻）；ref_no 存在渲染
 *   data-kb-image 联动锚点（§8.9 缺席不渲染）；加载失败 → 占位块（图标 + answer.kbImageUnavailable
 *   + title），**不触 toast、不触 reconcile、不置 degraded**（展示失败不是检索/生成失败）；
 * - 导出面（img-OQ-08 缺省裁决）：KB 图不进导出报告——导出为 markdown（answer_md 零图片标记），
 *   本组件不向任何导出链路供图，同源路径离开服务即失效，不嵌 base64。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import UiIcon from '@/components/icons/UiIcon.vue'
import { API_BASE_URL } from '@/api/client'
import { isKbImageUrl } from '@/api/kb'
import { isHttpUrl } from '@/utils/guards'
import type { TurnImageItem } from '@/types/api'

const props = defineProps<{ images: TurnImageItem[] }>()

const emit = defineEmits<{
  /** KB 图点击（origin:"kb" 条目；payload = 原条目——ref_no/来源解析归 TurnBlock/AnswerView） */
  open: [item: TurnImageItem]
}>()

const { t } = useI18n()

/** 加载失败的图 URL → web 卡静默隐藏 / KB 卡占位（§2：onerror 静默；§3 v1.54：KB 占位不隐藏） */
const failedUrls = ref(new Set<string>())

function onImgError(url: string): void {
  failedUrls.value.add(url)
  // Set 内部变更需替换引用以触发响应式
  failedUrls.value = new Set(failedUrls.value)
}

/** 行内条目视图分类（origin 二分支；模板声明式消费） */
type RowEntry = { kind: 'web' | 'kb' | 'kb-failed'; img: TurnImageItem }

const entries = computed<RowEntry[]>(() =>
  props.images.flatMap((img): RowEntry[] => {
    if (img.origin === 'kb') {
      if (!isKbImageUrl(img.url)) return []
      if (failedUrls.value.has(img.url)) return [{ kind: 'kb-failed', img }]
      return [{ kind: 'kb', img }]
    }
    if (!isHttpUrl(img.url) || failedUrls.value.has(img.url)) return []
    return [{ kind: 'web', img }]
  }),
)

/** 宽高键齐备时按宽高预留布局；缺任一键不预留（v1.13 缺键不渲染口径） */
function aspectStyle(img: TurnImageItem): Record<string, string> | null {
  if (typeof img.width === 'number' && typeof img.height === 'number' && img.height > 0) {
    return { aspectRatio: `${img.width} / ${img.height}` }
  }
  return null
}

/**
 * 卡片链接目标分级（PRD A6 / M1 验收）：合法来源页优先（完整形态）；
 * 否则回落原图直链（分级形态，M1 池条目仅 url 键）。两键均过协议白名单 ^https?://。
 */
function linkHref(img: TurnImageItem): string | undefined {
  if (img.source_url && isHttpUrl(img.source_url)) return img.source_url
  return isHttpUrl(img.url) ? img.url : undefined
}

/** KB 图 src：同源相对 URL 直用拼 API_BASE_URL（attachSrc 先例——直连形态 origin+完整路径） */
function kbSrc(img: TurnImageItem): string {
  return `${API_BASE_URL}${img.url}`
}

/**
 * KB 图 alt 文案（§7 v1.54 两键之一）：知识库图片：{title}；title 缺省回落「知识库图片」
 * （i18n 词条 {title} 插值空串后剥尾部分隔符——仅两键口径，不加第三键）。
 */
function kbAlt(img: TurnImageItem): string {
  const title = img.title ?? ''
  const label = t('answer.kbImageAlt', { title })
  return title !== '' ? label : label.replace(/[：:]\s*$/, '')
}
</script>

<template>
  <div v-if="entries.length > 0" class="img-row" data-testid="image-row">
    <template v-for="entry in entries" :key="entry.img.url">
      <!-- web 缺省分支：逐字节现状（外链形态） -->
      <a
        v-if="entry.kind === 'web'"
        class="img-card"
        :href="linkHref(entry.img)"
        :target="linkHref(entry.img) ? '_blank' : undefined"
        rel="noopener noreferrer"
      >
        <img
          class="img-el"
          :src="entry.img.url"
          :alt="entry.img.title ?? ''"
          :style="aspectStyle(entry.img)"
          loading="lazy"
          @error="onImgError(entry.img.url)"
        />
        <div v-if="entry.img.title" class="img-src">{{ entry.img.title }}</div>
      </a>
      <!-- KB 分支：不开外链，点击 emit open（溯源下钻链路） -->
      <button
        v-else-if="entry.kind === 'kb'"
        type="button"
        class="img-card kb-card"
        :data-kb-image="entry.img.ref_no"
        @click="emit('open', entry.img)"
      >
        <img
          class="img-el"
          :src="kbSrc(entry.img)"
          :alt="kbAlt(entry.img)"
          :style="aspectStyle(entry.img)"
          loading="lazy"
          @error="onImgError(entry.img.url)"
        />
        <div v-if="entry.img.title" class="img-src">{{ entry.img.title }}</div>
      </button>
      <!-- KB 加载失败占位：不隐藏、不 toast（展示失败≠检索/生成失败） -->
      <div
        v-else
        class="img-card kb-failed"
        data-testid="kb-image-failed"
        :data-kb-image="entry.img.ref_no"
      >
        <span class="kb-failed-box" :style="aspectStyle(entry.img)">
          <UiIcon name="i-image" size="sm" aria-hidden="true" />
          <span class="kb-failed-text">{{ $t('answer.kbImageUnavailable') }}</span>
        </span>
        <span v-if="entry.img.title" class="img-src">{{ entry.img.title }}</span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.img-row {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: var(--space-4);
  margin-bottom: var(--space-8);
}
.img-card {
  min-width: 0;
  display: block;
}
.img-el {
  width: 100%;
  aspect-ratio: 16 / 10;
  object-fit: cover;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-border);
  display: block;
  transition: transform var(--duration-base) var(--ease-out), border-color var(--duration-base) var(--ease-out);
}
.img-card:hover .img-el {
  transform: translateY(-2px);
  border-color: var(--color-border-strong);
}
.img-src {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: var(--space-2);
  color: var(--color-text-tertiary);
  font-size: var(--text-sm);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
/* KB 卡：button 复用卡片视觉（reset 按钮默认样式，§8.6 不自创样式——复用卡片 tokens） */
.img-card.kb-card {
  padding: 0;
  background: transparent;
  border: none;
  cursor: pointer;
  text-align: left;
  font: inherit;
  color: inherit;
}
/* [n]↔图片反向联动高亮（AnswerView onCite classList 注入；与 SourcePanel .src-card.cite-hit 同语义） */
.kb-card.cite-hit .img-el {
  border-color: var(--color-accent-border);
  box-shadow: 0 0 0 2px var(--color-accent-border);
}
/* KB 加载失败占位：宽高比占位容器（有宽高键则同尺寸预留）+ 图标/文案（中性灰，非报错红） */
.kb-failed-box {
  width: 100%;
  aspect-ratio: 16 / 10;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--space-1);
  border-radius: var(--radius-md);
  border: 1px dashed var(--color-border-strong);
  background: var(--color-surface-ghost);
  color: var(--color-text-tertiary);
  font-size: var(--text-xs);
}
.kb-failed-text {
  text-align: center;
}
@media (max-width: 720px) {
  .img-row {
    grid-template-columns: repeat(2, 1fr);
  }
}
</style>
