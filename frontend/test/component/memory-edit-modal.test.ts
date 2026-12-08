/**
 * test/component/memory-edit-modal.test.ts — MemoryEditModal 编辑/手工添加两用弹窗
 * （frontend-api.md §5 Memory 管理面 P1 组件族 v1.52；设计稿 07 ovl-add/ovl-edit 照稿）。
 * 壳复用 ThreadModal（§5 通用小件）；断言面：双模式（create/edit）预填/标题、1~500 前端
 * 先校验（提交门控）、category 七 chip 选择、提交载荷形状 {text, category}、关闭三通道、
 * 提交在途冻结（submitting）。
 */
import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import MemoryEditModal from '@/components/memory/MemoryEditModal.vue'
import { i18n } from '@/i18n'

function mountModal(overrides: Record<string, unknown> = {}) {
  return mount(MemoryEditModal, {
    props: {
      open: true,
      mode: 'create' as const,
      submitting: false,
      ...overrides,
    },
    global: { plugins: [i18n] },
  })
}

const textarea = (): HTMLTextAreaElement | null =>
  document.querySelector<HTMLTextAreaElement>('[data-testid="memory-edit-textarea"]')
const submitBtn = (): HTMLButtonElement | null =>
  document.querySelector<HTMLButtonElement>('[data-testid="memory-edit-submit"]')

beforeEach(() => {
  document.body.innerHTML = ''
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('MemoryEditModal 壳与双模式', () => {
  it('open=false 整块不渲染（Teleport 目标零节点）', () => {
    mountModal({ open: false })
    expect(document.querySelector('[data-testid="memory-edit-textarea"]')).toBeNull()
  })

  it('create 模式：标题「添加记忆」+ placeholder 引导文案 + 空文本提交禁用', async () => {
    const w = mountModal({ mode: 'create' })
    await w.vm.$nextTick()
    const panel = document.querySelector('[role="dialog"]')
    expect(panel).not.toBeNull()
    expect(panel!.getAttribute('aria-label')).toBe('添加记忆')
    expect(textarea()!.placeholder).toBe('记一条偏好、事实或指令…')
    expect(submitBtn()!.disabled).toBe(true)
    w.unmount()
  })

  it('edit 模式：标题「编辑记忆」+ initialText/initialCategory 预填（chip 选中态）', async () => {
    const w = mountModal({ mode: 'edit', initialText: '回答使用中文', initialCategory: 'style' })
    await w.vm.$nextTick()
    const panel = document.querySelector('[role="dialog"]')
    expect(panel!.getAttribute('aria-label')).toBe('编辑记忆')
    expect(textarea()!.value).toBe('回答使用中文')
    const styleChip = document.querySelector<HTMLButtonElement>('[data-testid="memory-edit-category-style"]')
    expect(styleChip!.classList.contains('active')).toBe(true)
    expect(submitBtn()!.disabled).toBe(false) // 预填合法 → 提交可用
    w.unmount()
  })

  it('create 模式缺省分类=fact（设计稿 add 弹窗「事实」active 形态）', async () => {
    const w = mountModal({ mode: 'create' })
    await w.vm.$nextTick()
    const factChip = document.querySelector<HTMLButtonElement>('[data-testid="memory-edit-category-fact"]')
    expect(factChip!.classList.contains('active')).toBe(true)
    w.unmount()
  })
})

describe('MemoryEditModal 校验与提交', () => {
  it('输入合法文本 → 提交可用；点击 emit submit({text, category}) 载荷形状', async () => {
    const w = mountModal({ mode: 'create' })
    await w.vm.$nextTick()
    await textarea()!.focus()
    // 直接驱动 textarea 事件（Teleport 后经 document 查询）
    textarea()!.value = '我的部署环境是 macOS + Docker Desktop'
    textarea()!.dispatchEvent(new Event('input', { bubbles: true }))
    await w.vm.$nextTick()
    expect(submitBtn()!.disabled).toBe(false)
    submitBtn()!.click()
    await w.vm.$nextTick()
    expect(w.emitted('submit')).toEqual([[{ text: '我的部署环境是 macOS + Docker Desktop', category: 'fact' }]])
    w.unmount()
  })

  it('纯空白文本（trim 后为空）→ 提交禁用（text 不可为空串契约前置）', async () => {
    const w = mountModal({ mode: 'edit', initialText: '有内容' })
    await w.vm.$nextTick()
    textarea()!.value = '   '
    textarea()!.dispatchEvent(new Event('input', { bubbles: true }))
    await w.vm.$nextTick()
    expect(submitBtn()!.disabled).toBe(true)
    w.unmount()
  })

  it('超 500 字符 → maxlength 属性硬帽 + 提交禁用（1~500 前端先校验，400001 服务端兜底）', async () => {
    const w = mountModal({ mode: 'edit', initialText: 'x'.repeat(500) })
    await w.vm.$nextTick()
    expect(textarea()!.getAttribute('maxlength')).toBe('500')
    expect(submitBtn()!.disabled).toBe(false)
    // jsdom 遵守 maxlength：追加不生效，直接以越界值驱动校验分支
    Object.defineProperty(textarea()!, 'value', { value: 'x'.repeat(501), writable: true })
    textarea()!.dispatchEvent(new Event('input', { bubbles: true }))
    await w.vm.$nextTick()
    expect(submitBtn()!.disabled).toBe(true)
    w.unmount()
  })

  it('category chip 点击切换选中态 → 提交载荷携带所选分类', async () => {
    const w = mountModal({ mode: 'create' })
    await w.vm.$nextTick()
    textarea()!.value = '技术问题优先查官方文档站点'
    textarea()!.dispatchEvent(new Event('input', { bubbles: true }))
    const sourceChip = document.querySelector<HTMLButtonElement>('[data-testid="memory-edit-category-source"]')
    sourceChip!.click()
    await w.vm.$nextTick()
    submitBtn()!.click()
    await w.vm.$nextTick()
    expect(w.emitted('submit')![0][0]).toEqual({ text: '技术问题优先查官方文档站点', category: 'source' })
    w.unmount()
  })

  it('submitting=true：提交钮禁用（在途冻结防连点）', async () => {
    const w = mountModal({ mode: 'edit', initialText: '回答使用中文', submitting: true })
    await w.vm.$nextTick()
    expect(submitBtn()!.disabled).toBe(true)
    w.unmount()
  })

  it('关闭通道：× 钮 emit close（Esc/遮罩通道归 ThreadModal 壳既有覆盖）', async () => {
    const w = mountModal({ mode: 'create' })
    await w.vm.$nextTick()
    document.querySelector<HTMLButtonElement>('[data-testid="thread-modal-close"]')!.click()
    await w.vm.$nextTick()
    expect(w.emitted('close')).toHaveLength(1)
    w.unmount()
  })
})
