/**
 * test/component/memory-view.test.ts — MemoryView 页组件层（frontend-api.md §5 MemoryView 行
 * v1.51 P0 五块；设计稿 07-memory P0 分区照稿）。
 * ①开关区三 Toggle 卡（含 profile_enabled，缺省渲染 开/开/关）；②ProfileCard 空态两分支
 * （A16 GWT#3）；③MemoryList+MemoryItemRow 只读形态（A16 GWT#4 零操作入口 + 来源追溯链 +
 * validity 徽标）；④403001 关闭态警示条（memory_enabled=false）；⑤三态（加载骨架/错误+重试/空态）
 * + 页码分页（KbDocPagination 先例）。store 动作经 memoryStore（api mock 断言经 store 层）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createRouter, createMemoryHistory } from 'vue-router'

import { ApiError } from '@/api/client'
import * as memoryApi from '@/api/memory'
import { i18n } from '@/i18n'
import MemoryView from '@/views/MemoryView.vue'
import type { MemoryItem, MemorySettings } from '@/types/api'

vi.mock('@/api/memory', () => ({
  fetchSettings: vi.fn(),
  updateSettings: vi.fn(),
  fetchItems: vi.fn(),
  fetchMemory: vi.fn(),
  fetchProfile: vi.fn(),
}))

vi.mock('@/composables/toast', () => ({
  toast: vi.fn(),
}))

const mockedFetchSettings = vi.mocked(memoryApi.fetchSettings)
const mockedUpdateSettings = vi.mocked(memoryApi.updateSettings)
const mockedFetchItems = vi.mocked(memoryApi.fetchItems)
const mockedFetchProfile = vi.mocked(memoryApi.fetchProfile)

const MEM_A = '0b1f3a2e-0000-4000-8000-000000000001'
const MEM_B = '0b1f3a2e-0000-4000-8000-000000000002'
const THREAD_ID = '7d2f0a1e-0000-4000-8000-000000000001'

function settings(partial: Partial<MemorySettings> = {}): MemorySettings {
  return {
    memory_enabled: true,
    implicit_learning_enabled: true,
    profile_enabled: false,
    updated_at: '2026-12-04T08:54:52.260661Z',
    ...partial,
  }
}

function item(partial: Partial<MemoryItem> = {}): MemoryItem {
  return {
    memory_id: MEM_A,
    text: '回答使用中文，代码注释用英文',
    category: 'style',
    origin: 'explicit',
    confidence: 1.0,
    importance: 1.0,
    score_eff: null,
    validity: 'current',
    superseded_by: null,
    thread_id: THREAD_ID,
    turn_id: 'c31b9d74-0000-4000-8000-000000000001',
    effective_at: null,
    expires_at: null,
    usage_count: 12,
    last_accessed_at: '2026-12-04T09:00:00Z',
    created_at: '2026-10-28T10:12:00Z',
    updated_at: '2026-11-28T10:12:00Z',
    ...partial,
  }
}

async function mountView(): Promise<VueWrapper> {
  // RouterLink（条目来源链）需真实 router 插件（memory history 隔离）
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/thread/:threadId', name: 'answer', component: { template: '<div/>' } }],
  })
  const w = mount(MemoryView, { global: { plugins: [i18n, router] } })
  await flushPromises()
  return w
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  mockedFetchSettings.mockResolvedValue(settings())
  mockedFetchProfile.mockResolvedValue({ markdown: '', updated_at: null })
  mockedFetchItems.mockResolvedValue({ total: 0, items: [] })
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('MemoryView 页骨架与开关区（P0 ①⑤）', () => {
  it('页头标题 + 三张开关卡（memory_enabled/implicit_learning_enabled/profile_enabled）缺省渲染 开/开/关', async () => {
    const w = await mountView()
    expect(w.find('[data-testid="memory-view"]').exists()).toBe(true)
    expect(w.find('[data-testid="memory-title"]').text()).toBe('记忆')

    const master = w.find('[data-testid="memory-toggle-memory_enabled"]')
    expect(master.exists()).toBe(true)
    expect(master.find('[role="switch"]').attributes('aria-checked')).toBe('true')
    expect(w.find('[data-testid="memory-toggle-implicit_learning_enabled"] [role="switch"]').attributes('aria-checked')).toBe('true')
    // profile_enabled 默认关（REQ-068 L2 opt-in，v1.6）
    expect(w.find('[data-testid="memory-toggle-profile_enabled"] [role="switch"]').attributes('aria-checked')).toBe('false')

    // 每卡 off 态行为预告（设计稿 D3 采纳形态）
    expect(master.text()).toContain('记忆总开关')
    expect(master.text()).toContain('关闭后新提问不使用也不写入记忆')
    expect(w.text()).toContain('关闭后不再生成和使用画像；已生成内容保留，可查看、可导出、可清空')
    w.unmount()
  })

  it('点击开关 → store.toggle → PUT 单字段体 + 响应回写（即时持久化）', async () => {
    mockedFetchItems.mockResolvedValue({ total: 0, items: [] })
    const w = await mountView()
    mockedUpdateSettings.mockResolvedValue(settings({ implicit_learning_enabled: false }))
    await w.find('[data-testid="memory-toggle-implicit_learning_enabled"] [role="switch"]').trigger('click')
    await flushPromises()
    expect(mockedUpdateSettings).toHaveBeenCalledWith({ implicit_learning_enabled: false })
    expect(w.find('[data-testid="memory-toggle-implicit_learning_enabled"] [role="switch"]').attributes('aria-checked')).toBe('false')
    w.unmount()
  })

  it('profile_enabled 开关引导态（A16 GWT#3 分支一）：未开启 badge + 引导文案 + 「开启画像」钮走 PUT {profile_enabled:true}', async () => {
    const w = await mountView()
    const card = w.find('[data-testid="memory-profile-card"]')
    expect(card.text()).toContain('未开启 · 默认关')
    expect(card.text()).toContain('开启个人画像后，这里将总结你的偏好与背景')
    mockedUpdateSettings.mockResolvedValue(settings({ profile_enabled: true }))
    await w.find('[data-testid="profile-enable-cta"]').trigger('click')
    await flushPromises()
    expect(mockedUpdateSettings).toHaveBeenCalledWith({ profile_enabled: true })
    w.unmount()
  })

  it('已开启未生成态（A16 GWT#3 分支二）：「已开启 · 尚未生成」+ 画像尚未生成空态，无开启钮', async () => {
    mockedFetchSettings.mockResolvedValue(settings({ profile_enabled: true }))
    const w = await mountView()
    const card = w.find('[data-testid="memory-profile-card"]')
    expect(card.text()).toContain('已开启 · 尚未生成')
    expect(card.text()).toContain('画像尚未生成')
    expect(w.find('[data-testid="profile-enable-cta"]').exists()).toBe(false)
    w.unmount()
  })

  it('总开关关闭态（403001 页面级警示条，设计稿交互态 10/A14 GWT#3）：警示条渲染且 off 预告保留', async () => {
    mockedFetchSettings.mockResolvedValue(settings({ memory_enabled: false }))
    const w = await mountView()
    const strip = w.find('[data-testid="memory-disabled-strip"]')
    expect(strip.exists()).toBe(true)
    expect(strip.attributes('role')).toBe('alert')
    expect(strip.text()).toContain('记忆功能已关闭')
    w.unmount()
  })

  it('settings 加载失败：toast 服务端 message + 开关区失败终态错误条渲染', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    mockedFetchSettings.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    const w = await mountView()
    expect(mockedToast).toHaveBeenCalledWith('网络异常，请稍后重试')
    expect(w.find('[data-testid="memory-view"]').exists()).toBe(true)
    w.unmount()
    mockedToast.mockClear()
  })

  it('settings 加载失败终态：开关区错误条 + 重试钮重载成功后恢复开关卡', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    mockedFetchSettings.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    const w = await mountView()
    // 失败终态：错误条渲染（err-panel 形态复用），骨架与开关卡皆不渲染
    const panel = w.find('[data-testid="memory-settings-error-panel"]')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('加载失败')
    expect(panel.text()).toContain('网络异常，请稍后重试')
    expect(w.find('[data-testid="memory-skeleton"]').exists()).toBe(false)
    expect(w.find('[data-testid="memory-toggle-memory_enabled"]').exists()).toBe(false)
    expect(mockedToast).toHaveBeenCalledTimes(1) // 首载 toast 一次，错误条不双报
    // 重试在途保护：按钮禁用 + err-d 占位文案（防连点并发 loadSettings）
    let resolveRetry!: (v: MemorySettings) => void
    mockedFetchSettings.mockReturnValue(
      new Promise((resolve) => {
        resolveRetry = resolve
      }),
    )
    const retryBtn = w.find('[data-testid="memory-settings-retry"]')
    await retryBtn.trigger('click')
    await flushPromises()
    expect(retryBtn.attributes('disabled')).toBeDefined()
    expect(w.find('[data-testid="memory-settings-error-panel"]').text()).toContain('加载中')
    // 重试成功 → 错误条退场、开关卡恢复
    resolveRetry(settings())
    await flushPromises()
    expect(w.find('[data-testid="memory-settings-error-panel"]').exists()).toBe(false)
    expect(w.find('[data-testid="memory-toggle-memory_enabled"]').exists()).toBe(true)
    expect(mockedFetchSettings).toHaveBeenCalledTimes(2)
    expect(mockedToast).toHaveBeenCalledTimes(1) // 重试路径不 toast 双报
    w.unmount()
    mockedToast.mockClear()
  })

  it('settings 加载失败重试仍失败：停留错误条且消息更新', async () => {
    mockedFetchSettings.mockRejectedValueOnce(new ApiError('500001', '第一次失败'))
    mockedFetchSettings.mockRejectedValue(new ApiError('500001', '第二次失败'))
    const w = await mountView()
    const panel = w.find('[data-testid="memory-settings-error-panel"]')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('第一次失败')
    await w.find('[data-testid="memory-settings-retry"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="memory-settings-error-panel"]').exists()).toBe(true)
    expect(w.find('[data-testid="memory-settings-error-panel"]').text()).toContain('第二次失败')
    w.unmount()
  })
})

describe('MemoryView 条目列表（P0 ③ 只读 + 三态 + 分页）', () => {
  it('只读卡渲染：text 主体 + category/origin/validity 徽标 + 弱化元数据 + 来源追溯链；零操作入口（A16 GWT#4）', async () => {
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item()] })
    const w = await mountView()
    const row = w.find('[data-testid="memory-item-0b1f3a2e-0000-4000-8000-000000000001"]')
    expect(row.exists()).toBe(true)
    expect(row.text()).toContain('回答使用中文，代码注释用英文')
    expect(row.text()).toContain('风格')
    expect(row.text()).toContain('显式指令')
    expect(row.text()).toContain('生效')
    expect(row.text()).toContain('重要度 1')
    expect(row.text()).toContain('置信 1')
    expect(row.text()).toContain('命中 12 次')
    // 来源追溯链（thread_id 非空 → 来源会话链接）
    const srcLink = row.find('[data-testid="memory-src-link"]')
    expect(srcLink.exists()).toBe(true)
    expect(srcLink.attributes('href')).toBe(`/thread/${THREAD_ID}`)
    // A16 GWT#4 只读约束：卡片内零按钮（编辑/删除/添加），唯一交互=来源链接
    expect(row.findAll('button')).toHaveLength(0)
    w.unmount()
  })

  it('空态（A16 GWT#2）：「还没有记忆条目」且无报错', async () => {
    const w = await mountView()
    expect(w.find('[data-testid="memory-empty"]').exists()).toBe(true)
    expect(w.find('[data-testid="memory-empty"]').text()).toContain('还没有记忆条目')
    w.unmount()
  })

  it('加载失败态：错误条 + 重试钮（管理面显式呈现——与轮内静默分域）', async () => {
    mockedFetchItems.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/thread/:threadId', name: 'answer', component: { template: '<div/>' } }],
    })
    const w = mount(MemoryView, { global: { plugins: [i18n, router] } })
    await flushPromises()
    const panel = w.find('[data-testid="memory-error-panel"]')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('加载失败')
    expect(panel.text()).toContain('网络异常，请稍后重试')
    mockedFetchItems.mockResolvedValue({ total: 0, items: [] })
    await w.find('[data-testid="memory-retry"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="memory-error-panel"]').exists()).toBe(false)
    w.unmount()
  })

  it('加载中：骨架占位（skeleton），不渲染错误/空态', async () => {
    let resolveItems!: (v: { total: number; items: MemoryItem[] }) => void
    mockedFetchItems.mockReturnValue(
      new Promise((resolve) => {
        resolveItems = resolve
      }),
    )
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/thread/:threadId', name: 'answer', component: { template: '<div/>' } }],
    })
    const w = mount(MemoryView, { global: { plugins: [i18n, router] } })
    await flushPromises()
    expect(w.find('[data-testid="memory-skeleton"]').exists()).toBe(true)
    expect(w.find('[data-testid="memory-empty"]').exists()).toBe(false)
    resolveItems({ total: 0, items: [] })
    await flushPromises()
    expect(w.find('[data-testid="memory-skeleton"]').exists()).toBe(false)
    w.unmount()
  })

  it('validity 徽标映射（照稿 D6）：superseded 灰 outline 灰显卡、expired 中性、pending_review 琥珀（P1 数据域渲染分支在位）', async () => {
    mockedFetchItems.mockResolvedValue({
      total: 3,
      items: [
        item({ memory_id: MEM_A, validity: 'superseded', text: '旧条' }),
        item({ memory_id: MEM_B, validity: 'expired', text: '过期条' }),
        item({ memory_id: '0b1f3a2e-0000-4000-8000-000000000003', validity: 'pending_review', text: '待裁决条' }),
      ],
    })
    const w = await mountView()
    const rows = w.findAll('[data-testid^="memory-item-"]')
    expect(rows).toHaveLength(3)
    expect(rows[0]!.text()).toContain('已被替代')
    expect(rows[0]!.classes().join(' ')).toContain('is-dim')
    expect(rows[1]!.text()).toContain('已过期')
    expect(rows[2]!.text()).toContain('待裁决')
    w.unmount()
  })

  it('手工添加条目（thread_id=null）：来源链不渲染（防御形态）', async () => {
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item({ origin: 'user_manual', thread_id: null, turn_id: null })] })
    const w = await mountView()
    expect(w.find('[data-testid="memory-src-link"]').exists()).toBe(false)
    expect(w.text()).toContain('手工添加')
    w.unmount()
  })

  it('分页：total>50 渲染页码控件；翻页走 store.goToPage（offset 推进）', async () => {
    mockedFetchItems.mockResolvedValue({ total: 60, items: [item()] })
    const w = await mountView()
    const pagi = w.find('[data-testid="memory-pagination"]')
    expect(pagi.exists()).toBe(true)
    expect(mockedFetchItems).toHaveBeenCalledWith({ limit: 50, offset: 0 })
    mockedFetchItems.mockResolvedValue({ total: 60, items: [item({ text: '第 2 页条目' })] })
    // 翻第 2 页（KbDocPagination 页码钮 aria-label 第 {n} 页）
    const page2 = pagi.findAll('button').find((b) => b.text() === '2')
    await page2!.trigger('click')
    await flushPromises()
    expect(mockedFetchItems).toHaveBeenLastCalledWith({ limit: 50, offset: 50 })
    expect(w.text()).toContain('第 2 页条目')
    w.unmount()
  })

  it('单页（total≤50）不渲染分页控件（totalPages≤1 不渲染先例）', async () => {
    mockedFetchItems.mockResolvedValue({ total: 3, items: [item()] })
    const w = await mountView()
    expect(w.find('[data-testid="memory-pagination"]').exists()).toBe(false)
    w.unmount()
  })
})
