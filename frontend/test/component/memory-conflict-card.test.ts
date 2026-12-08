/**
 * test/component/memory-conflict-card.test.ts — MemoryConflictCard 冲突审批卡（D9）
 * （frontend-api.md §5 Memory 管理面 P1 组件族 v1.52 增名组件行 + memory-api §4.16/4.17
 * 冻结形状；设计稿 07 ④ 冲突审批卡照稿 + D8 四裁决=契约四值 new|old|both|dismiss；
 * ADR-M5：异步管理面审批、非轮内弹窗）。
 * 安全面：text_head 为记忆语料（≤80 服务端截断）——纯文本插值、禁 v-html（红线）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import * as memoryApi from '@/api/memory'
import MemoryConflictCard from '@/components/memory/MemoryConflictCard.vue'
import { i18n } from '@/i18n'
import type { MemoryConflictItem } from '@/types/api'

vi.mock('@/api/memory', () => ({
  fetchSettings: vi.fn(),
  updateSettings: vi.fn(),
  fetchItems: vi.fn(),
  fetchMemory: vi.fn(),
  fetchProfile: vi.fn(),
  addItem: vi.fn(),
  editItem: vi.fn(),
  removeItem: vi.fn(),
  clearAll: vi.fn(),
  exportMemory: vi.fn(),
  saveProfile: vi.fn(),
  restoreItem: vi.fn(),
  loadConflicts: vi.fn(),
  resolveConflict: vi.fn(),
}))

vi.mock('@/composables/toast', () => ({
  toast: vi.fn(),
}))

const mockedResolveConflict = vi.mocked(memoryApi.resolveConflict)

const CONFLICT: MemoryConflictItem = {
  memory_id: '0b1f3a2e-0000-4000-8000-000000000002',
  text_head: '用户讨厌喝咖啡，会议讨论尽量约在下午。',
  against: { memory_id: '0b1f3a2e-0000-4000-8000-000000000001', text_head: '用户喜欢喝咖啡，上午的会议都可以接受。' },
  review: { created_at: '2026-12-01T08:00:00Z', deadline: '2026-12-08T08:00:00Z' },
  policy: 'hybrid',
}

function mountCard(conflict: MemoryConflictItem = CONFLICT) {
  return mount(MemoryConflictCard, {
    props: { conflict },
    global: { plugins: [i18n] },
  })
}

// 非 Teleport 组件——断言走 wrapper API（与 edit/clear 两弹窗的 document 查询路径不同源）
const verdictChip = (w: ReturnType<typeof mountCard>, verdict: 'new' | 'old' | 'both' | 'dismiss') =>
  w.find(`[data-testid="memory-conflict-verdict-${verdict}"]`)
const submitBtn = (w: ReturnType<typeof mountCard>) => w.find('[data-testid="memory-conflict-submit"]')
const noteTa = (w: ReturnType<typeof mountCard>) => w.find('[data-testid="memory-conflict-note"]')

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  document.body.innerHTML = ''
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('MemoryConflictCard 渲染（D9 照稿）', () => {
  it('新旧条目双栏：候选新条/现行条徽标 + 双方 text_head 纯文本 + deadline 提示', () => {
    const w = mountCard()
    const card = w.find('[data-testid="memory-conflict-card"]')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('候选新条目')
    expect(card.text()).toContain('现行条目')
    expect(card.text()).toContain('用户讨厌喝咖啡，会议讨论尽量约在下午。')
    expect(card.text()).toContain('用户喜欢喝咖啡，上午的会议都可以接受。')
    // 与既有记忆冲突（契约 §4.16 against 投影）+ deadline（2026-12-08 前回落提示）
    expect(card.text()).toContain('与既有记忆冲突')
    expect(card.text()).toContain('2026-12-08')
    expect(card.text()).toContain('按时间新者优先自动回落')
    w.unmount()
  })

  it('四裁决 chip=契约四值 new|old|both|dismiss（D8），缺省选中 new', () => {
    const w = mountCard()
    expect(verdictChip(w, 'new').exists()).toBe(true)
    expect(verdictChip(w, 'old').exists()).toBe(true)
    expect(verdictChip(w, 'both').exists()).toBe(true)
    expect(verdictChip(w, 'dismiss').exists()).toBe(true)
    expect(verdictChip(w, 'new').classes()).toContain('active')
    expect(verdictChip(w, 'old').classes()).not.toContain('active')
    w.unmount()
  })

  it('note 输入：maxlength=500 硬帽 + placeholder；裁决组 role=group a11y', () => {
    const w = mountCard()
    expect(noteTa(w).attributes('maxlength')).toBe('500')
    expect(noteTa(w).attributes('placeholder')).toContain('备注')
    expect(w.find('[role="group"][aria-label="裁决选项"]').exists()).toBe(true)
    w.unmount()
  })
})

describe('MemoryConflictCard 提交裁决（§4.17）', () => {
  it('缺省 verdict=new + 空 note（不携带 note 键）→ store.resolveConflict(memory_id, {verdict:"new"}) → emit resolved', async () => {
    mockedResolveConflict.mockResolvedValue({ resolved: true })
    const w = mountCard()
    await submitBtn(w).trigger('click')
    await flushPromises()

    expect(mockedResolveConflict).toHaveBeenCalledWith(CONFLICT.memory_id, { verdict: 'new' })
    expect(w.emitted('resolved')).toHaveLength(1)
    w.unmount()
  })

  it('切换 verdict=both + 备注 → 载荷携带 verdict+note', async () => {
    mockedResolveConflict.mockResolvedValue({ resolved: true })
    const w = mountCard()
    await verdictChip(w, 'both').trigger('click')
    await noteTa(w).setValue('两条都成立')
    await submitBtn(w).trigger('click')
    await flushPromises()

    expect(mockedResolveConflict).toHaveBeenCalledWith(CONFLICT.memory_id, { verdict: 'both', note: '两条都成立' })
    w.unmount()
  })

  it('失败：toast 服务端 message + 卡片保留（emit resolved 不发——可重试），submitting 收口', async () => {
    const { toast } = await import('@/composables/toast')
    let resolveReject!: () => void
    mockedResolveConflict.mockReturnValue(
      new Promise((_resolve, reject) => {
        resolveReject = () => reject(new ApiError('400001', 'verdict 非法'))
      }),
    )
    const w = mountCard()
    const btn = submitBtn(w)
    await btn.trigger('click')
    expect(btn.attributes('disabled')).toBeDefined() // 在途冻结
    resolveReject()
    await flushPromises()

    expect(toast).toHaveBeenCalledWith('verdict 非法')
    expect(w.emitted('resolved')).toBeUndefined()
    expect(submitBtn(w).attributes('disabled')).toBeUndefined()
    w.unmount()
  })
})
