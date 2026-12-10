/**
 * test/component/profile-edit-modal.test.ts — ProfileEditModal 组件层（memory-api.md §4.11
 * PUT profile ≤2000；f12 清偿 2026-12-10——ProfileCard「P1 编辑态归 MemoryEditModal 同域」
 * 落地承载）。
 * 断言面：壳（ThreadModal dialog 语义）+ 预填 + maxlength 硬帽 + 空值合法（=清空画像不受
 * 开关限制 §4.11 v1.6）+ trim 提交 + 关闭通道（cancel/×；Esc 由壳自身测试面承载）+
 * 提交在途冻结提交钮。
 * 壳经 Teleport 挂 document.body（w.find 不可达）——内容断言/事件触发统一走
 * document.querySelector + .click()（memory-view.test.ts 弹窗断言同款先例）。
 */
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'

import { i18n } from '@/i18n'
import ProfileEditModal from '@/components/memory/ProfileEditModal.vue'

function mountModal(props: { open?: boolean; initialMarkdown?: string; submitting?: boolean } = {}) {
  return mount(
    ProfileEditModal,
    {
      props: {
        open: true,
        initialMarkdown: '',
        ...props,
      },
      global: { plugins: [i18n] },
    },
  )
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('ProfileEditModal（§4.11 profile 编辑弹窗——f12 清偿）', () => {
  it('壳渲染：ThreadModal dialog 语义（aria-label=编辑画像）+ textarea + 计数器 + 提交/取消钮', () => {
    const w = mountModal()
    const dialog = document.querySelector('[role="dialog"][aria-label="编辑画像"]')
    expect(dialog).not.toBeNull()
    expect(document.querySelector('[data-testid="profile-edit-textarea"]')).not.toBeNull()
    expect(document.querySelector('[data-testid="profile-edit-submit"]')!.textContent).toContain('保存')
    expect(document.querySelector('[data-testid="profile-edit-cancel"]')!.textContent).toContain('取消')
    w.unmount()
  })

  it('预填：initialMarkdown 注入 textarea；maxlength=2000 硬帽；计数器同步', () => {
    const w = mountModal({ initialMarkdown: '用户偏好中文回答' })
    const ta = document.querySelector<HTMLTextAreaElement>('[data-testid="profile-edit-textarea"]')!
    expect(ta.value).toBe('用户偏好中文回答')
    expect(ta.getAttribute('maxlength')).toBe('2000')
    expect(document.querySelector('.ta-counter')!.textContent).toBe('用户偏好中文回答'.length + ' / 2000')
    w.unmount()
  })

  it('空值合法提交（=清空画像不受双开关限制 §4.11 v1.6）：空 textarea 提交钮可用、submit emit {markdown:""}', async () => {
    const w = mountModal({ initialMarkdown: '' })
    expect(document.querySelector('[data-testid="profile-edit-submit"]')!.hasAttribute('disabled')).toBe(false)
    document.querySelector<HTMLButtonElement>('[data-testid="profile-edit-submit"]')!.click()
    await flushPromises()
    expect(w.emitted('submit')).toEqual([[{ markdown: '' }]])
    w.unmount()
  })

  it('提交 trim：带首尾空白→trim 后载荷；纯空白→空串（清空语义）', async () => {
    const w = mountModal({ initialMarkdown: '  内容  ' })
    document.querySelector<HTMLButtonElement>('[data-testid="profile-edit-submit"]')!.click()
    await flushPromises()
    expect(w.emitted('submit')).toEqual([[{ markdown: '内容' }]])
    w.unmount()

    const w2 = mountModal({ initialMarkdown: '   \n  ' })
    document.querySelector<HTMLButtonElement>('[data-testid="profile-edit-submit"]')!.click()
    await flushPromises()
    expect(w2.emitted('submit')).toEqual([[{ markdown: '' }]])
    w2.unmount()
  })

  it('cancel/× 关闭通道 emit close；open=false 不渲染', async () => {
    const w = mountModal()
    document.querySelector<HTMLButtonElement>('[data-testid="profile-edit-cancel"]')!.click()
    await flushPromises()
    expect(w.emitted('close')).toHaveLength(1)
    document.querySelector<HTMLButtonElement>('[data-testid="thread-modal-close"]')!.click()
    await flushPromises()
    expect(w.emitted('close')).toHaveLength(2)
    w.unmount()

    const closed = mountModal({ open: false })
    expect(document.querySelector('[data-testid="profile-edit-textarea"]')).toBeNull()
    closed.unmount()
  })

  it('提交在途冻结：submitting=true 提交钮 disabled 且点击零 emit', async () => {
    const w = mountModal({ initialMarkdown: '内容', submitting: true })
    expect(document.querySelector('[data-testid="profile-edit-submit"]')!.hasAttribute('disabled')).toBe(true)
    document.querySelector<HTMLButtonElement>('[data-testid="profile-edit-submit"]')!.click()
    await flushPromises()
    expect(w.emitted('submit')).toBeUndefined()
    w.unmount()
  })
})
