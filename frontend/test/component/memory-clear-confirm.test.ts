/**
 * test/component/memory-clear-confirm.test.ts — ClearConfirmModal 清空二次确认弹窗
 * （frontend-api.md §5 Memory 管理面 P1 组件族 v1.52 + memory-api §4.8「前端需二次确认」；
 * 设计稿 ovl-clear 照稿：scope 两档 radio（缺省 auto）+ alertdialog 危险确认）。
 */
import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import ClearConfirmModal from '@/components/memory/ClearConfirmModal.vue'
import { i18n } from '@/i18n'

function mountModal(overrides: Record<string, unknown> = {}) {
  return mount(ClearConfirmModal, {
    props: {
      open: true,
      submitting: false,
      ...overrides,
    },
    global: { plugins: [i18n] },
  })
}

const confirmBtn = (): HTMLButtonElement | null =>
  document.querySelector<HTMLButtonElement>('[data-testid="memory-clear-submit"]')
const radio = (scope: 'auto' | 'all'): HTMLInputElement | null =>
  document.querySelector<HTMLInputElement>(`[data-testid="memory-clear-scope-${scope}"]`)

beforeEach(() => {
  document.body.innerHTML = ''
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('ClearConfirmModal（§4.8 二次确认）', () => {
  it('alertdialog 语义 + 警示文案（scope=all 联动清画像警示在列）+ open=false 不渲染', async () => {
    const w = mountModal()
    await w.vm.$nextTick()
    const panel = document.querySelector('[role="alertdialog"]')
    expect(panel).not.toBeNull()
    expect(panel!.getAttribute('aria-label')).toBe('清空记忆')
    expect(document.body.textContent).toContain('将删除全部记忆条目与画像文档，不可恢复')
    w.unmount()

    const w2 = mountModal({ open: false })
    await w2.vm.$nextTick()
    expect(document.querySelector('[role="alertdialog"]')).toBeNull()
    w2.unmount()
  })

  it('scope 两档 radio，缺省 auto 选中（设计稿 ovl-clear 缺省形态）', async () => {
    const w = mountModal()
    await w.vm.$nextTick()
    expect(radio('auto')!.checked).toBe(true)
    expect(radio('all')!.checked).toBe(false)
    // 两档描述文案（auto=保留显式/手工；all=联动清空画像）
    expect(document.body.textContent).toContain('保留显式')
    expect(document.body.textContent).toContain('联动清空个人画像')
    w.unmount()
  })

  it('缺省确认 emit confirm("auto")；切换 all 后 emit confirm("all")', async () => {
    const w = mountModal()
    await w.vm.$nextTick()
    confirmBtn()!.click()
    await w.vm.$nextTick()
    expect(w.emitted('confirm')).toEqual([['auto']])

    radio('all')!.click()
    await w.vm.$nextTick()
    expect(radio('all')!.checked).toBe(true)
    confirmBtn()!.click()
    await w.vm.$nextTick()
    expect(w.emitted('confirm')).toEqual([['auto'], ['all']])
    w.unmount()
  })

  it('submitting=true：确认钮禁用（在途冻结）', async () => {
    const w = mountModal({ submitting: true })
    await w.vm.$nextTick()
    expect(confirmBtn()!.disabled).toBe(true)
    w.unmount()
  })

  it('关闭通道：× 钮 emit close', async () => {
    const w = mountModal()
    await w.vm.$nextTick()
    document.querySelector<HTMLButtonElement>('[data-testid="thread-modal-close"]')!.click()
    await w.vm.$nextTick()
    expect(w.emitted('close')).toHaveLength(1)
    w.unmount()
  })
})
