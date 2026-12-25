<script setup lang="ts">
/**
 * GeneratedFileZone — 轮级「生成文件」区（M7 REQ-077/A63；frontend-api.md §5 GeneratedFileZone
 * 行 + §3 stage 行 v1.56 四态映射；设计稿 docs/design/07-file-gen.html 七板 D1~D13 消费面）。
 *
 * 数据源 = turnStore 每轮投影（§4 v1.56）：fileGenState 四态 + generatedFiles（ArtifactBrief
 * 冻结五键）+ stages[] file_gen failed 行 detail（失败可读原因）；组件自身零网络零 store。
 *
 * 契约面：
 *   - 四态：生成中（role=status + aria-live=polite，spinner 无下载钮——附属面零阻断）/ 成功
 *     单文件卡（D4 整卡=单一交互目标，button 语义 + 卡内「下载」视觉标签）/ 成功多文件列表
 *     （D5 ≤3 逐行 role=listitem）/ 失败（danger 淡底 + detail 话术直渲 + 安抚词条 + 无下载
 *     无重试钮——一期重试=重问 A63⑤，服务端自动修复重试前端不可见 OQ-65b）；
 *   - 非空壳（A63①）：done 零文件防御形态整块零渲染；TurnBlock 侧 v-if=fileGenState!=='idle'
 *     双重门控，非文件轮连占位容器都不产出；
 *   - 类型视觉两层（D3/D13 v1.57）：已知类型（seed pdf/docx/xlsx）专属文字徽标块+专属 token 色；
 *     未知/未来类型走通用兜底=i-file 中性图标块+扩展名 mono 徽标+中性 token（零新增类型色，
 *     零硬编码未知类型全称——aria-label 不含类型名，⑦ 板注③）；缺扩展名按 content_type 子类型
 *     回退（§5 v1.57 映射序）；
 *   - 下载 = 按 DOWNLOAD_PATH_PATTERN 构造 §5.3 线形 /api/v1/threads/{tid}/artifacts/{aid}/
 *     download（AnswerActions.vue:91 同款守卫先例，等价 download_path 语义；服务端 200
 *     FileResponse + Content-Disposition attachment，前端零 blob/createObjectURL）；
 *     非法形态（非 UUID tid/aid 契约回归）该行降级纯文本零交互零 toast（静默降级沿
 *     ArtifactPanel 行先例）；点击实时请求不缓存（§5.3 点击时以实时路径请求）；
 *   - a11y（D10）：aria-label 携带完整文件名·类型全称·大小（兜底行文件名+大小）；焦点环走
 *     全局 :focus-visible；长文件名单行 ellipsis + aria-label 完整名（D9 读屏不截断）。
 * 样式全走 tokens.css 既有变量 + v1.5 文件类型语义色（§8.6 不自创；.spin 16px/.fgen-meta
 * gap 2px 等页面级局部值沿设计稿 §注释逐处钉注）。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import UiIcon from '@/components/icons/UiIcon.vue'
import { formatBytes } from '@/utils/artifactDisplay'
import type { ArtifactBrief } from '@/types/api'
import type { FileGenState } from '@/stores/turn'

const props = defineProps<{
  state: FileGenState
  files: ArtifactBrief[]
  threadId: string
  /** 失败可读原因（= stages[] 最新 file_gen failed 行 detail 透传；服务端固定类别话术权威） */
  failReason?: string | null
}>()

const { t } = useI18n()

/** 下载线形守卫（AnswerActions.vue:91 DOWNLOAD_PATH_PATTERN 同款——tid/aid 非 UUID 契约回归防线） */
const DOWNLOAD_PATH_PATTERN = /^\/api\/v1\/threads\/[0-9a-f-]{36}\/artifacts\/[0-9a-f-]{36}\/download$/

/** 已知类型 seed（§5 v1.57 一期：pdf/docx/xlsx——专属徽标+语义色；白名单热更扩展自动落兜底） */
const KNOWN_EXTS = new Set(['pdf', 'docx', 'xlsx'])

/** 扩展名解析（§5 v1.57 映射序：filename 扩展名优先、缺省按 content_type 子类型回退） */
function extOf(file: ArtifactBrief): string {
  const dot = file.filename.lastIndexOf('.')
  if (dot >= 0 && dot < file.filename.length - 1) return file.filename.slice(dot + 1).toLowerCase()
  const slash = file.content_type.indexOf('/')
  return slash >= 0 ? file.content_type.slice(slash + 1).toLowerCase() : ''
}

/** 类型视觉两层（D3/D13）：已知=文字徽标块（字面=类型缩写大写）；未知=中性图标块（i-file） */
function badgeOf(file: ArtifactBrief): { literal: string | null; cls: string } {
  const ext = extOf(file)
  if (KNOWN_EXTS.has(ext)) return { literal: ext.toUpperCase(), cls: `ftype-${ext}` }
  return { literal: null, cls: 'ftype-generic' }
}

/** 类型全称（已知类型 i18n 词条；未知类型 null——前端不为未知类型硬编码全称，D13） */
function typeNameOf(file: ArtifactBrief): string | null {
  const ext = extOf(file)
  return KNOWN_EXTS.has(ext) ? t(`answer.fileGen.type.${ext}`) : null
}

/** 行投影（≤3 防御截断——A61⑥ 上限面服务端承载，前端兜底）：href 非法形态降级纯文本 */
interface ZoneRow {
  file: ArtifactBrief
  href: string | null
  aria: string
  literal: string | null
  cls: string
  typeName: string | null
  ext: string
  size: string
}
const rows = computed<ZoneRow[]>(() =>
  props.files.slice(0, 3).map((file) => {
    const path = `/api/v1/threads/${props.threadId}/artifacts/${file.artifact_id}/download`
    const href = DOWNLOAD_PATH_PATTERN.test(path) ? path : null
    const badge = badgeOf(file)
    const typeName = typeNameOf(file)
    const size = formatBytes(file.size_bytes)
    const aria =
      typeName !== null
        ? t('answer.fileGen.ariaKnown', { name: file.filename, type: typeName, size })
        : t('answer.fileGen.ariaGeneric', { name: file.filename, size })
    return { file, href, aria, literal: badge.literal, cls: badge.cls, typeName, ext: extOf(file), size }
  }),
)

/** 单文件卡投影（rows 恰 1；null=列表形态或空） */
const singleRow = computed<ZoneRow | null>(() => (rows.value.length === 1 ? (rows.value[0] ?? null) : null))

/**
 * 防御截断可见注记（评审 P2 #5 清偿）：OQ-56 契约 ≤3、上限面服务端承载（file_gen 配置域），
 * 前端 rows>3 截断为防御面——如实披露「仅显示前 3 个（上限见设置）」，不给静默丢行的错觉。
 * >3 恒为列表形态（单卡/失败/running 分支天然不触发），注记只挂列表分支尾部。
 */
const truncated = computed(() => props.files.length > 3)

/** 下载（§5.3：构造线形锚点即时请求，服务端 FileResponse 驱动；零 blob/createObjectURL） */
function download(row: ZoneRow): void {
  if (row.href === null) return
  const anchor = document.createElement('a')
  anchor.href = row.href
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
}
</script>

<template>
  <!-- done 零文件防御形态：整块零渲染（非空壳 A63①——正常 done 恒有 artifacts，此为防御面） -->
  <section
    v-if="state === 'running' || state === 'failed' || rows.length > 0"
    class="fgen"
    data-testid="fgen-zone"
    :role="rows.length > 1 ? 'list' : state === 'running' || state === 'failed' ? 'status' : undefined"
    :aria-live="state === 'running' ? 'polite' : undefined"
    :aria-label="rows.length > 1 ? $t('answer.fileGen.listLabel', { n: rows.length }) : $t('answer.fileGen.title')"
  >
    <!-- ① 生成中（D2/D10：spinner 无下载钮；role=status + aria-live=polite） -->
    <div v-if="state === 'running'" class="fgen-prog" data-testid="fgen-running">
      <div class="fgen-prog-head">
        <span class="spin" aria-hidden="true"></span>
        {{ $t('answer.fileGen.running') }}
      </div>
    </div>

    <!-- ④ 失败（D6：danger 淡底内联条；主行=detail 话术直渲（文本插值禁 v-html）；无下载无重试） -->
    <div v-else-if="state === 'failed'" class="fgen-fail" role="status" data-testid="fgen-fail">
      <UiIcon name="i-alert" size="md" class="fail-ico" aria-hidden="true" />
      <div>
        <div class="fgen-fail-t" data-testid="fgen-fail-title">{{ failReason || $t('answer.fileGen.failedTitle') }}</div>
        <div class="fgen-fail-d" data-testid="fgen-fail-desc">{{ $t('answer.fileGen.unaffected') }}</div>
      </div>
    </div>

    <!-- ② 成功 · 单文件卡（D4 整卡单交互目标；href 非法整卡降级纯文本零 toast） -->
    <template v-else-if="singleRow !== null">
      <button
        v-if="singleRow.href !== null"
        type="button"
        class="fgen-card"
        data-testid="fgen-card"
        :title="singleRow.aria"
        :aria-label="singleRow.aria"
        @click="download(singleRow)"
      >
        <span class="ftype" :class="singleRow.cls" data-testid="fgen-type" aria-hidden="true">
          {{ singleRow.literal }}<UiIcon v-if="singleRow.literal === null" name="i-file" size="md" />
        </span>
        <span class="fgen-meta">
          <span class="fgen-name" data-testid="fgen-name">{{ singleRow.file.filename }}</span>
          <span class="fgen-sub">
            <template v-if="singleRow.typeName !== null">{{ singleRow.typeName }}<span class="sep">·</span></template>
            <span v-if="singleRow.literal === null" class="ext-pill" data-testid="fgen-ext">.{{ singleRow.ext }}</span>
            <span v-if="singleRow.literal === null" class="sep-ext">·</span>
            <span data-testid="fgen-size">{{ singleRow.size }}</span>
          </span>
        </span>
        <span class="fgen-dl" aria-hidden="true"><UiIcon name="i-download" size="sm" />{{ $t('answer.fileGen.download') }}</span>
      </button>
      <div v-else class="fgen-card fgen-card-static" data-testid="fgen-static">
        <span class="ftype" :class="singleRow.cls" data-testid="fgen-type" aria-hidden="true">
          {{ singleRow.literal }}<UiIcon v-if="singleRow.literal === null" name="i-file" size="md" />
        </span>
        <span class="fgen-meta">
          <span class="fgen-name" data-testid="fgen-name">{{ singleRow.file.filename }}</span>
          <span class="fgen-sub">
            <span v-if="singleRow.literal === null" class="ext-pill" data-testid="fgen-ext">.{{ singleRow.ext }}</span>
            <span v-if="singleRow.literal === null" class="sep-ext">·</span>
            <span data-testid="fgen-size">{{ singleRow.size }}</span>
          </span>
        </span>
      </div>
    </template>

    <!-- ③ 成功 · 多文件列表（D5：行=单一交互目标 role=listitem；混排中单行 href 非法降级纯文本行） -->
    <div v-else class="fgen-list">
      <template v-for="row in rows" :key="row.file.artifact_id">
        <button
          v-if="row.href !== null"
          type="button"
          class="fgen-row"
          role="listitem"
          data-testid="fgen-row"
          :title="row.aria"
          :aria-label="row.aria"
          @click="download(row)"
        >
          <span class="ftype" :class="row.cls" data-testid="fgen-type" aria-hidden="true">
            {{ row.literal }}<UiIcon v-if="row.literal === null" name="i-file" size="md" />
          </span>
          <span class="fgen-name" data-testid="fgen-name">{{ row.file.filename }}</span>
          <span class="fgen-size" data-testid="fgen-size">
            <span v-if="row.literal === null" class="ext-pill" data-testid="fgen-ext">.{{ row.ext }}</span>
            <span v-if="row.literal === null" class="sep-ext">·</span>{{ row.size }}
          </span>
          <UiIcon name="i-download" size="sm" class="fgen-dl-ico" aria-hidden="true" />
        </button>
        <div v-else class="fgen-row fgen-row-static" role="listitem" data-testid="fgen-static">
          <span class="ftype" :class="row.cls" data-testid="fgen-type" aria-hidden="true">
            {{ row.literal }}<UiIcon v-if="row.literal === null" name="i-file" size="md" />
          </span>
          <span class="fgen-name" data-testid="fgen-name">{{ row.file.filename }}</span>
          <span class="fgen-size" data-testid="fgen-size">{{ row.size }}</span>
        </div>
      </template>
      <!-- 防御截断可见注记（P2 #5：rows>3 防御面如实披露；正常 ≤3 面零噪音不渲染） -->
      <p v-if="truncated" class="fgen-trunc" data-testid="fgen-truncated-note">
        {{ $t('answer.fileGen.truncatedNote') }}
      </p>
    </div>
  </section>
</template>

<style scoped>
/* 落位与间距沿设计稿 .fgen（正文后、操作行前；margin-bottom=space-5 同 Timeline 先例） */
.fgen {
  margin: 0 0 var(--space-5);
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
/* 文件类型徽标块（D3：文字=深字置于亮块；40px=tokens .icon-btn 档；radius-sm tokens） */
.ftype {
  width: 40px;
  height: 40px;
  flex: none;
  display: grid;
  place-items: center;
  border-radius: var(--radius-sm);
  font-size: var(--text-xs);
  font-weight: var(--weight-semibold);
  letter-spacing: var(--tracking-tight);
  color: var(--color-text-inverse);
  user-select: none;
}
.ftype-pdf { background: var(--color-file-pdf); }
.ftype-docx { background: var(--color-file-docx); }
.ftype-xlsx { background: var(--color-file-xlsx); }
/* 通用兜底图标块（D13：全部现有中性 token，零新增类型色） */
.ftype-generic {
  background: var(--color-surface-active);
  border: 1px solid var(--color-border-strong);
  color: var(--color-text-secondary);
}
.ext-pill {
  display: inline-block;
  font-family: var(--font-mono);
  font-size: var(--text-xs);
  line-height: 1.4;
  background: var(--color-surface-active);
  border: 1px solid var(--color-border);
  border-radius: 4px; /* tokens .tbl code 先例值（设计稿 §注释） */
  padding: 0 var(--space-1);
  color: var(--color-text-secondary);
}
.sep-ext { margin: 0 var(--space-1); color: var(--color-text-faint); }
/* 成功 · 单文件卡（D4：整卡=单一交互目标；min-height=--hit-min 触控标准） */
.fgen-card {
  display: flex;
  align-items: center;
  gap: var(--space-4);
  width: 100%;
  text-align: left;
  min-height: var(--hit-min);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
  transition:
    background var(--duration-fast) var(--ease-out),
    border-color var(--duration-fast) var(--ease-out);
}
.fgen-card:hover { background: var(--color-surface-hover); border-color: var(--color-border-strong); }
.fgen-card:active { background: var(--color-surface-active); }
.fgen-card-static { cursor: default; }
.fgen-card-static:hover { background: var(--color-surface); border-color: var(--color-border); }
.fgen-meta { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; } /* 2px 贴排（设计稿 §注释：间距标尺无 2px 档） */
.fgen-name {
  font-size: var(--text-base);
  font-weight: var(--weight-medium);
  color: var(--color-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.fgen-sub {
  font-size: var(--text-sm);
  color: var(--color-text-tertiary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  display: inline-flex;
  align-items: center;
}
.fgen-sub .sep { margin: 0 var(--space-1); color: var(--color-text-faint); }
.fgen-dl {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
  height: 32px; /* = tokens .btn-sm 档（交互目标由整卡承担） */
  padding: 0 var(--space-3);
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-full);
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
  color: var(--color-text-primary);
  transition: background var(--duration-fast) var(--ease-out), border-color var(--duration-fast) var(--ease-out);
}
.fgen-card:hover .fgen-dl { background: var(--color-surface-active); }
/* 成功 · 多文件列表（D5：容器卡 + 行分隔；行 ≥--hit-min） */
.fgen-list {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
.fgen-row {
  display: flex;
  align-items: center;
  gap: var(--space-4);
  width: 100%;
  min-height: var(--hit-min);
  padding: var(--space-2) var(--space-4);
  background: var(--color-surface);
  text-align: left;
  transition: background var(--duration-fast) var(--ease-out);
}
.fgen-row + .fgen-row { border-top: 1px solid var(--color-border-faint); }
.fgen-row:hover { background: var(--color-surface-hover); }
.fgen-row:active { background: var(--color-surface-active); }
.fgen-row-static { cursor: default; }
.fgen-row-static:hover { background: var(--color-surface); }
.fgen-row .fgen-name { flex: 1; min-width: 0; font-size: var(--text-base); }
.fgen-row .fgen-size { flex: none; font-size: var(--text-sm); color: var(--color-text-tertiary); font-variant-numeric: tabular-nums; display: inline-flex; align-items: center; }
.fgen-dl-ico { flex: none; color: var(--color-text-tertiary); transition: color var(--duration-fast) var(--ease-out); }
.fgen-row:hover .fgen-dl-ico { color: var(--color-text-secondary); }
/* 防御截断可见注记（P2 #5：列表容器外注意行；text-xs/tertiary 沿 .fgen-sub token 面） */
.fgen-trunc {
  margin: 0;
  padding: var(--space-2) var(--space-4) 0;
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
}
/* 生成中态（附属面纪律：正文已完成、文件区零阻断；无下载钮） */
.fgen-prog {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
}
.fgen-prog-head {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  font-size: var(--text-base);
  font-weight: var(--weight-medium);
  color: var(--color-text-primary);
}
.spin {
  width: 16px; /* 16px = .icon-sm 图标档（设计稿 §注释） */
  height: 16px;
  flex: none;
  border-radius: var(--radius-full);
  border: 2px solid var(--color-accent-border);
  border-top-color: var(--color-accent);
  animation: fgen-spin 0.9s linear infinite;
}
@keyframes fgen-spin { to { transform: rotate(360deg); } }
/* 失败态（D6：danger 淡底内联条，沿 06 稿 err-strip 视觉语言；无下载钮、无重试钮） */
.fgen-fail {
  display: flex;
  align-items: flex-start;
  gap: var(--space-3);
  background: var(--color-danger-bg);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
}
.fail-ico { color: var(--color-danger); margin-top: 1px; flex: none; }
.fgen-fail-t { font-size: var(--text-sm); font-weight: var(--weight-medium); color: var(--color-danger); }
.fgen-fail-d { margin-top: 2px; font-size: var(--text-sm); color: var(--color-text-secondary); line-height: 1.55; } /* 2px 贴排同 .fgen-meta 先例 */
@media (prefers-reduced-motion: reduce) {
  .spin { animation: none; }
}
</style>
