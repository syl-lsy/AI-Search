<script setup lang="ts">
/**
 * AnswerRenderer — answer_md 渲染组件（frontend-api.md §5 AnswerRenderer 行）。
 *
 * - markdown-it + DOMPurify（白名单 + §2 http/https 协议白名单）+ highlight.js（renderer.ts）；
 * - [n] 引用标注 → 可点击 sup.cite，点击上抛 cite(refNo) 与 sources 面板 ref_no 联动（REQ-003）；
 * - 标题 id 由渲染器生成（renderer.ts postProcess，锚点定位目标保留）；headings 上抛事件已随
 *   「锚点只保留用户问题」（2026-11-14 修复项③）移除——renderer.ts 仍返回 headings（渲染器
 *   契约不变，仅组件层不再上抛）；
 * - thinking 折叠区自 v1.49 起挂载于 Timeline 阶段行（StageThinkingDisclosure，§5——
 *   「答案区上方独立区块 ThinkingPanel」形态作废），不在本组件内部；
 * - 渲染节奏（streaming-buffer 规则 14/17）：markdown 源经 70ms 限频批驱动重解析——流式期间
 *   「每帧全量重解析」收敛为「≤70ms 一批」，窗口内合批尾帧取最新值（终值不丢）；
 *   headingPrefix 变更不经限频（computed 直连 props，立即生效——多轮去重命名空间静态不变）；
 * - 代码块操作面（复制/下载，renderer.ts 净化后注入 chrome）：事件委托消费——点击与键盘
 *   （Enter/Space，原生 button 语义）统一走 runCodeAction；复制/下载成功与失败均有瞬时
 *   反馈态（图标/aria 词条切换+状态类配色，1.6s 自恢复——失败零反馈会让用户误以为已成功；
 *   流式 70ms 重渲染会重置反馈态，接受——不为它外置状态复杂度）。i18n 走模块单例
 *   i18n.global.t（Composer t 响应式 locale 变化；组件保持既有挂载契约——消费面无需
 *   注册 i18n 插件）。
 */
import { computed } from 'vue'

import { i18n } from '@/i18n'
import {
  CODE_BLOCK_ICONS,
  codeLangOf,
  extForLang,
  renderAnswerMarkdown,
} from '@/components/markdown/renderer'
import { useThrottledSource } from '@/components/markdown/renderThrottle'

const props = defineProps<{
  markdown: string
  /** 标题 id 命名空间（多轮同页去重——如 turn id 短前缀） */
  headingPrefix: string
}>()

const emit = defineEmits<{
  cite: [refNo: number]
}>()

const t = i18n.global.t

const throttledMarkdown = useThrottledSource(() => props.markdown)
const rendered = computed(() =>
  renderAnswerMarkdown(throttledMarkdown.value, {
    headingPrefix: props.headingPrefix,
    codeBlockLabels: { copy: t('codeBlock.copy'), download: t('codeBlock.download') },
  }),
)

function refNoFrom(target: EventTarget | null): number | null {
  const el = target instanceof Element ? target.closest('sup.cite[data-ref-no]') : null
  if (!el) return null
  const n = Number(el.getAttribute('data-ref-no'))
  return Number.isFinite(n) && n > 0 ? n : null
}

function onBodyClick(e: MouseEvent): void {
  const refNo = refNoFrom(e.target)
  if (refNo !== null) {
    emit('cite', refNo)
    return
  }
  const hit = codeActionFrom(e.target)
  if (hit !== null) void runCodeAction(hit)
}

/** 键盘可达（sup.cite 携带 tabindex=0 + role=button；代码块操作钮为原生 button）：
 *  Enter/空格激活，与点击等价 */
function onBodyKeydown(e: KeyboardEvent): void {
  if (e.key !== 'Enter' && e.key !== ' ') return
  const refNo = refNoFrom(e.target)
  if (refNo !== null) {
    e.preventDefault()
    emit('cite', refNo)
    return
  }
  const hit = codeActionFrom(e.target)
  if (hit !== null) {
    e.preventDefault() // 压制原生 click 激活，防双触发
    void runCodeAction(hit)
  }
}

/* ---------- 代码块操作面（复制/下载，事件委托；chrome 结构由 renderer.ts 注入） ---------- */

type CodeAction = 'copy' | 'download'
interface CodeActionHit {
  action: CodeAction
  btn: HTMLButtonElement
}

/** 复制反馈态自恢复窗（流式重渲染会重置——接受，不外置状态） */
const CODE_FEEDBACK_MS = 1600
const feedbackTimers = new WeakMap<HTMLElement, ReturnType<typeof setTimeout>>()

function codeActionFrom(target: EventTarget | null): CodeActionHit | null {
  const el = target instanceof Element ? target.closest('button[data-code-action]') : null
  if (!(el instanceof HTMLButtonElement)) return null
  const action = el.getAttribute('data-code-action')
  if (action !== 'copy' && action !== 'download') return null
  return { action, btn: el }
}

function codeTextFrom(btn: HTMLElement): { text: string; lang: string | null } {
  const code = btn.closest('.code-block')?.querySelector('pre > code') ?? null
  return { text: code?.textContent ?? '', lang: code !== null ? codeLangOf(code) : null }
}

/** 复制（clipboard API 优先；不可用/失败降级隐藏 textarea + execCommand——非安全上下文兜底） */
async function copyTextWithFallback(text: string): Promise<boolean> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // 剪贴板写入失败（权限/焦点）→ 落 execCommand 降级
    }
  }
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('readonly', '')
    ta.style.position = 'fixed'
    ta.style.top = '-9999px'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    ta.remove()
    return ok
  } catch {
    return false
  }
}

/** 按钮基态动作（反馈态还原图标/词条按动作区分——失败态复制/下载共用一套机制） */
function baseActionOf(btn: HTMLButtonElement): 'copy' | 'download' {
  return btn.getAttribute('data-code-action') === 'download' ? 'download' : 'copy'
}

/** 复制/下载反馈态（copied/failed）：图标/词条切换（i18n）+ 状态类，反馈窗后自恢复基态。
 *  失败态（评审 P2 #3 清偿）——复制/下载失败零反馈会让用户误以为已成功，与成功同款
 *  1.6s 瞬时窗自恢复；下载钮基态图标为 download，还原按动作区分 */
function showBtnFeedback(btn: HTMLButtonElement, state: 'copied' | 'failed'): void {
  const prev = feedbackTimers.get(btn)
  if (prev !== undefined) clearTimeout(prev)
  const action = baseActionOf(btn)
  const msg =
    state === 'copied'
      ? t('codeBlock.copied')
      : action === 'download'
        ? t('codeBlock.downloadFailed')
        : t('codeBlock.copyFailed')
  btn.classList.add(state)
  btn.innerHTML = state === 'copied' ? CODE_BLOCK_ICONS.copied : CODE_BLOCK_ICONS.fail
  btn.setAttribute('aria-label', msg)
  btn.setAttribute('title', msg)
  const timer = setTimeout(() => {
    feedbackTimers.delete(btn)
    btn.classList.remove(state)
    btn.innerHTML = action === 'download' ? CODE_BLOCK_ICONS.download : CODE_BLOCK_ICONS.copy
    const base = t(action === 'download' ? 'codeBlock.download' : 'codeBlock.copy')
    btn.setAttribute('aria-label', base)
    btn.setAttribute('title', base)
  }, CODE_FEEDBACK_MS)
  feedbackTimers.set(btn, timer)
}

/** 块序号（评审 P3 #4 清偿）：点击时按 document DOM 内 .code-block 序次算号（1 起始）——
 *  时间线多轮多块同页时下载文件名不再同名；未挂载/找不到回落 1（防御面） */
function codeBlockOrdinal(btn: HTMLElement): number {
  const block = btn.closest('.code-block')
  if (block === null) return 1
  const idx = Array.from(document.querySelectorAll('.code-block')).indexOf(block)
  return idx >= 0 ? idx + 1 : 1
}

/** 下载（前端本地 Blob——AnswerActions「导出 Markdown」同手法；命名 snippet-N.{ext|txt}：
 *  映射表外语言回落语言串本身作扩展名（extForLang），无语言缺省 txt） */
function downloadCodeText(btn: HTMLElement, text: string, lang: string | null): void {
  const ext = lang !== null ? extForLang(lang) : null
  const blob = new Blob([text], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `snippet-${codeBlockOrdinal(btn)}.${ext ?? 'txt'}`
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(url)
}

async function runCodeAction(hit: CodeActionHit): Promise<void> {
  const { text, lang } = codeTextFrom(hit.btn)
  if (!text) return
  if (hit.action === 'copy') {
    const ok = await copyTextWithFallback(text)
    if (ok) showBtnFeedback(hit.btn, 'copied')
    else {
      // 失败可见反馈 + console.warn 留痕（误以为已复制比零反馈更伤）
      showBtnFeedback(hit.btn, 'failed')
      console.warn('[AnswerRenderer] 代码块复制失败')
    }
  } else {
    try {
      downloadCodeText(hit.btn, text, lang)
    } catch (error) {
      showBtnFeedback(hit.btn, 'failed')
      console.warn('[AnswerRenderer] 代码块下载失败', error)
    }
  }
}
</script>

<template>
  <div
    class="answer-md"
    data-testid="answer-renderer"
    @click="onBodyClick"
    @keydown="onBodyKeydown"
    v-html="rendered.html"
  />
</template>

<style scoped>
/* 答案排版基线（docs/design/02-answer.html 页面级样式 + tokens 变量） */
.answer-md {
  min-width: 0;
}
.answer-md :deep(p) {
  font-size: var(--text-md);
  line-height: var(--text-md--lh);
  color: var(--color-text-primary);
  margin-bottom: var(--space-4);
}
.answer-md :deep(> p:first-of-type) {
  /* 粗体结论首句（设计稿 .lead 语义） */
  font-size: var(--text-lg);
  line-height: 1.75;
  font-weight: var(--weight-semibold);
}
.answer-md :deep(h2) {
  font-size: var(--text-xl);
  line-height: var(--text-xl--lh);
  font-weight: var(--weight-semibold);
  margin: var(--space-8) 0 var(--space-4);
}
.answer-md :deep(h1),
.answer-md :deep(h3),
.answer-md :deep(h4) {
  font-weight: var(--weight-semibold);
  margin: var(--space-6) 0 var(--space-3);
}
.answer-md :deep(ul),
.answer-md :deep(ol) {
  margin: 0 0 var(--space-4) var(--space-6);
}
.answer-md :deep(li) {
  font-size: var(--text-md);
  line-height: var(--text-md--lh);
  margin-bottom: var(--space-1);
}
.answer-md :deep(a) {
  color: var(--color-accent);
}
.answer-md :deep(a:hover) {
  color: var(--color-accent-hover);
}
.answer-md :deep(blockquote) {
  border-left: 2px solid var(--color-border-strong);
  padding-left: var(--space-3);
  color: var(--color-text-secondary);
  margin: 0 0 var(--space-4);
}
.answer-md :deep(code) {
  font-family: var(--font-mono);
  font-size: 13px;
  background: var(--color-surface-active);
  border: 1px solid var(--color-border);
  border-radius: 4px;
  padding: 1px 6px;
}
.answer-md :deep(pre) {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  padding: var(--space-3) var(--space-4);
  overflow-x: auto;
  margin-bottom: var(--space-4);
}
.answer-md :deep(pre code) {
  background: none;
  border: 0;
  padding: 0;
}
.answer-md :deep(table) {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--text-sm);
}
.answer-md :deep(th) {
  text-align: left;
  font-weight: var(--weight-medium);
  color: var(--color-text-secondary);
  background: var(--color-surface-active);
  padding: 10px 14px;
  border-bottom: 1px solid var(--color-border);
  white-space: nowrap;
}
.answer-md :deep(td) {
  padding: 10px 14px;
  border-bottom: 1px solid var(--color-border-faint);
  vertical-align: top;
}
.answer-md :deep(img) {
  max-width: 100%;
  border-radius: var(--radius-md);
}
/* 内联引用角标（设计稿 sup.cite：青蓝淡底，点击定位来源卡 REQ-003） */
.answer-md :deep(sup.cite) {
  font-size: 11px;
  line-height: 1;
  color: var(--color-accent);
  background: var(--color-accent-bg);
  border-radius: 4px;
  padding: 2px 4px;
  margin: 0 2px;
  cursor: pointer;
  user-select: none;
}
.answer-md :deep(sup.cite:hover) {
  background: var(--color-accent-border);
}
/* 代码块 chrome（复制/下载操作面——结构由 renderer.ts 净化后注入，本组件事件委托消费；
   头条气质沿既有 pre 边框/圆角体系：border/radius 同 pre、头条底色沿表头 surface-active 先例） */
.answer-md :deep(.code-block) {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-surface);
  margin-bottom: var(--space-4);
  overflow: hidden; /* 头条与圆角一体裁切；pre 横向滚动仍在内部 */
}
.answer-md :deep(.code-block pre) {
  /* pre 自身描边/圆角/外距上移至 .code-block 承载，避免双框 */
  border: 0;
  border-radius: 0;
  margin: 0;
}
.answer-md :deep(.code-block-bar) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  padding: var(--space-1-5) var(--space-3);
  background: var(--color-surface-active);
  border-bottom: 1px solid var(--color-border);
}
.answer-md :deep(.code-block-lang) {
  font-family: var(--font-mono);
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  user-select: none;
}
.answer-md :deep(.code-block-actions) {
  display: flex;
  align-items: center;
  gap: var(--space-1);
}
.answer-md :deep(.code-block-btn) {
  /* 26px 紧凑钮盒——本文件既有非 token 字号先例（13px）同尺度的小尺寸面 */
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: var(--radius-sm);
  color: var(--color-text-secondary);
  transition: background var(--duration-fast) var(--ease-out),
    color var(--duration-fast) var(--ease-out);
}
.answer-md :deep(.code-block-btn:hover) {
  background: var(--color-surface-ghost);
  color: var(--color-text-primary);
}
.answer-md :deep(.code-block-btn svg) {
  width: 16px;
  height: 16px;
}
.answer-md :deep(.code-block-btn.copied) {
  color: var(--color-success);
}
/* 失败反馈态（P2 #3：复制/下载失败同款瞬时窗——danger 配色与图标/词条切换对齐） */
.answer-md :deep(.code-block-btn.failed) {
  color: var(--color-danger);
}
</style>
