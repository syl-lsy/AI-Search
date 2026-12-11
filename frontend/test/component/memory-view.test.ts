/**
 * test/component/memory-view.test.ts — MemoryView 页组件层（frontend-api.md §5 MemoryView 行
 * v1.51 P0 五块 + v1.52 P1 编辑面；设计稿 07-memory 分区照稿）。
 * P0：①开关区三 Toggle 卡（含 profile_enabled，缺省渲染 开/开/关）；②ProfileCard 空态两分支
 * （A16 GWT#3）；③MemoryList+MemoryItemRow 形态（来源追溯链 + validity 徽标）；④403001 关闭态
 * 警示条（memory_enabled=false）；⑤三态（加载骨架/错误+重试/空态）+ 页码分页。
 * P1（批次 5）：手工添加入口 + MemoryEditModal（create/edit 两模式）/ 行级编辑删除恢复 /
 * ClearConfirmModal 二次确认 / MemoryExportButton / MemoryConflictCard（D9）/
 * 400001 PII 直拒固定词条 toast 分支 + 404001 goneToast 分支。
 * A21 GWT⑥ 编辑门控（memory-api v1.12，2026-12-10）：§4.6 PATCH items 补 403001 →
 * 行级编辑钮禁用投影（删除/恢复/清空/导出零扩面照常）+ 弹窗在途竞态兜底固定词条 toast。
 * store 动作经 memoryStore（api mock 断言经 store 层）。A16 GWT#4「零操作入口」为 P0 期口径，
 * P1 行级操作落位后翻改为「current 行=编辑+删除两钮、非 current 行增恢复钮」形态断言。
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
import type { ExtractionJob, ExtractionJobDetail, MemoryConflictItem, MemoryItem, MemorySettings } from '@/types/api'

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
  loadJobs: vi.fn(),
  jobDetail: vi.fn(),
  triggerJob: vi.fn(),
}))

vi.mock('@/composables/toast', () => ({
  toast: vi.fn(),
}))

const mockedFetchSettings = vi.mocked(memoryApi.fetchSettings)
const mockedUpdateSettings = vi.mocked(memoryApi.updateSettings)
const mockedFetchItems = vi.mocked(memoryApi.fetchItems)
const mockedFetchProfile = vi.mocked(memoryApi.fetchProfile)
const mockedAddItem = vi.mocked(memoryApi.addItem)
const mockedEditItem = vi.mocked(memoryApi.editItem)
const mockedRemoveItem = vi.mocked(memoryApi.removeItem)
const mockedClearAll = vi.mocked(memoryApi.clearAll)
const mockedSaveProfile = vi.mocked(memoryApi.saveProfile)
const mockedRestoreItem = vi.mocked(memoryApi.restoreItem)
const mockedLoadConflicts = vi.mocked(memoryApi.loadConflicts)
const mockedResolveConflict = vi.mocked(memoryApi.resolveConflict)
const mockedLoadJobs = vi.mocked(memoryApi.loadJobs)
const mockedJobDetail = vi.mocked(memoryApi.jobDetail)
const mockedTriggerJob = vi.mocked(memoryApi.triggerJob)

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

function conflict(partial: Partial<MemoryConflictItem> = {}): MemoryConflictItem {
  return {
    memory_id: MEM_B,
    text_head: '用户讨厌喝咖啡，会议讨论尽量约在下午。',
    against: { memory_id: MEM_A, text_head: '用户喜欢喝咖啡' },
    review: { created_at: '2026-12-01T08:00:00Z', deadline: '2026-12-08T08:00:00Z' },
    policy: 'hybrid',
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

function job(partial: Partial<ExtractionJob> = {}): ExtractionJob {
  return {
    job_id: '5e2d9a6b-0000-4000-8000-000000000001',
    thread_id: THREAD_ID,
    trigger_type: 'thread_idle',
    status: 'completed',
    input_turn_count: 6,
    applied_count: 3,
    fail_reason: null,
    // 真实后端形态（FE-2）：MemoryJobUsage{total_tokens: int|None, cost_usd: float|None}——
    // cost_usd 沿 M2 先例恒 null（USD 换算通道不可得），勿用 §7.2 done.usage 四键形态
    usage: { total_tokens: 18400, cost_usd: null },
    started_at: '2026-11-01T09:05:00Z',
    finished_at: '2026-11-01T09:05:24Z',
    created_at: '2026-11-01T09:05:00Z',
    ...partial,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  mockedFetchSettings.mockResolvedValue(settings())
  mockedFetchProfile.mockResolvedValue({ markdown: '', updated_at: null })
  mockedFetchItems.mockResolvedValue({ total: 0, items: [] })
  mockedLoadConflicts.mockResolvedValue({ total: 0, items: [] })
  mockedLoadJobs.mockResolvedValue({ total: 0, items: [] })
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
  it('条目卡渲染：text 主体 + category/origin/validity 徽标 + 弱化元数据 + 来源追溯链 + 行级操作钮（P1 编辑/删除）', async () => {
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
    // P1 行级操作（批次 5 起；A16 GWT#4 零操作口径随 P1 落位翻改）：
    // current 条目 = 编辑 + 删除两钮、无恢复钮（§4.15 current 无可恢复态 400001）
    const editBtn = row.find('[data-testid="memory-row-edit"]')
    const delBtn = row.find('[data-testid="memory-row-delete"]')
    expect(editBtn.exists()).toBe(true)
    expect(editBtn.attributes('aria-label')).toBe('编辑')
    expect(delBtn.exists()).toBe(true)
    expect(delBtn.attributes('aria-label')).toBe('删除')
    expect(row.find('[data-testid="memory-row-restore"]').exists()).toBe(false)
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

describe('MemoryView P1 编辑面（批次 5：添加/编辑/删除/恢复/清空/导出/冲突）', () => {
  it('手工添加入口：列表区头「添加记忆」钮可见；点击 → MemoryEditModal create 模式打开；提交调 store.addItem + 列表刷新', async () => {
    mockedFetchItems.mockResolvedValue({ total: 0, items: [] })
    const w = await mountView()
    const addBtn = w.find('[data-testid="memory-add"]')
    expect(addBtn.exists()).toBe(true)
    expect(addBtn.attributes('disabled')).toBeUndefined()
    await addBtn.trigger('click')
    expect(document.querySelector('[data-testid="memory-edit-textarea"]')).not.toBeNull()
    expect(document.querySelector('[role="dialog"]')!.getAttribute('aria-label')).toBe('添加记忆')
    // 提交：输入文本后点添加
    const ta = document.querySelector<HTMLTextAreaElement>('[data-testid="memory-edit-textarea"]')!
    ta.value = '我的部署环境是 macOS + Docker Desktop'
    ta.dispatchEvent(new Event('input', { bubbles: true }))
    await flushPromises()
    const created = item({ memory_id: MEM_B, text: '我的部署环境是 macOS + Docker Desktop', origin: 'user_manual', thread_id: null, turn_id: null })
    mockedAddItem.mockResolvedValue(created)
    document.querySelector<HTMLButtonElement>('[data-testid="memory-edit-submit"]')!.click()
    await flushPromises()
    expect(mockedAddItem).toHaveBeenCalledWith({ text: '我的部署环境是 macOS + Docker Desktop', category: 'fact' })
    // 提交成功弹窗关闭 + 列表刷新（回第 1 页）
    expect(document.querySelector('[data-testid="memory-edit-textarea"]')).toBeNull()
    expect(mockedFetchItems).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0 }))
    w.unmount()
  })

  it('总开关关闭（memory_enabled=false）：添加记忆钮 + 条目行级编辑钮禁用（403001 门控投影——§4.5/§4.6，后者 memory-api v1.12 补登=A21 GWT⑥ 编辑门控），删除/恢复/清空/导出照常可用（零扩面）', async () => {
    mockedFetchSettings.mockResolvedValue(settings({ memory_enabled: false }))
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item({ validity: 'superseded' })] })
    const w = await mountView()
    expect(w.find('[data-testid="memory-disabled-strip"]').exists()).toBe(true)
    expect(w.find('[data-testid="memory-add"]').attributes('disabled')).toBeDefined()
    // §4.6 PATCH items 403001（v1.12 补登）→ 行级编辑钮禁用（ProfileCard editDisabled 同款先例）
    expect(w.find('[data-testid="memory-row-edit"]').attributes('disabled')).toBeDefined()
    // 零扩面：删除/恢复/清空/导出不受门（PRD A21 GWT⑥ 原文「删除/清空/导出/查看均成功」；§4.7/4.8/4.9 无 403001）
    expect(w.find('[data-testid="memory-row-delete"]').attributes('disabled')).toBeUndefined()
    expect(w.find('[data-testid="memory-row-restore"]').exists()).toBe(true)
    expect(w.find('[data-testid="memory-clear"]').attributes('disabled')).toBeUndefined()
    expect(w.find('[data-testid="memory-export"]').attributes('disabled')).toBeUndefined()
    w.unmount()
  })

  it('行级编辑：编辑钮 → MemoryEditModal edit 模式预填；提交调 store.editItem(memoryId, body) 并关闭弹窗', async () => {
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item()] })
    const w = await mountView()
    await w.find('[data-testid="memory-row-edit"]').trigger('click')
    const ta = document.querySelector<HTMLTextAreaElement>('[data-testid="memory-edit-textarea"]')!
    expect(ta.value).toBe('回答使用中文，代码注释用英文')
    expect(document.querySelector('[role="dialog"]')!.getAttribute('aria-label')).toBe('编辑记忆')
    const edited = item({ text: '回答使用繁体中文', origin: 'user_edit' })
    mockedEditItem.mockResolvedValue(edited)
    ta.value = '回答使用繁体中文'
    ta.dispatchEvent(new Event('input', { bubbles: true }))
    await flushPromises()
    document.querySelector<HTMLButtonElement>('[data-testid="memory-edit-submit"]')!.click()
    await flushPromises()
    expect(mockedEditItem).toHaveBeenCalledWith(MEM_A, { text: '回答使用繁体中文', category: 'style' })
    expect(document.querySelector('[data-testid="memory-edit-textarea"]')).toBeNull()
    w.unmount()
  })

  it('行级删除：删除钮 → 删除确认 alertdialog（物理删除唯一出口语义）；取消不调用；确认调 store.removeItem', async () => {
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item()] })
    const w = await mountView()
    await w.find('[data-testid="memory-row-delete"]').trigger('click')
    const dialog = document.querySelector('[role="alertdialog"][aria-label="删除这条记忆？"]')
    expect(dialog).not.toBeNull()
    expect(dialog!.textContent).toContain('删除后不可恢复，确定删除该条记忆？')
    // 取消：不调用
    document.querySelector<HTMLButtonElement>('[data-testid="memory-delete-cancel"]')!.click()
    await flushPromises()
    expect(mockedRemoveItem).not.toHaveBeenCalled()
    // 再开、确认
    await w.find('[data-testid="memory-row-delete"]').trigger('click')
    mockedRemoveItem.mockResolvedValue({ deleted: true })
    document.querySelector<HTMLButtonElement>('[data-testid="memory-delete-confirm"]')!.click()
    await flushPromises()
    expect(mockedRemoveItem).toHaveBeenCalledWith(MEM_A)
    expect(document.querySelector('[role="alertdialog"]')).toBeNull()
    w.unmount()
  })

  it('行级恢复：superseded 条目显示恢复钮 → 调 store.restoreItem；pending_review 条目无恢复钮（§4.15/4.16 分域）', async () => {
    mockedFetchItems.mockResolvedValue({
      total: 2,
      items: [item({ memory_id: MEM_A, validity: 'superseded' }), item({ memory_id: MEM_B, validity: 'pending_review' })],
    })
    const w = await mountView()
    const rowA = w.find(`[data-testid="memory-item-${MEM_A}"]`)
    const rowB = w.find(`[data-testid="memory-item-${MEM_B}"]`)
    expect(rowA.find('[data-testid="memory-row-restore"]').exists()).toBe(true)
    expect(rowB.find('[data-testid="memory-row-restore"]').exists()).toBe(false)
    mockedRestoreItem.mockResolvedValue(item({ validity: 'current' }))
    await rowA.find('[data-testid="memory-row-restore"]').trigger('click')
    await flushPromises()
    expect(mockedRestoreItem).toHaveBeenCalledWith(MEM_A)
    w.unmount()
  })

  it('404001 gone toast：removeItem 失败 404001 → 固定词条「该条记忆已不存在」（D14 两 toast 分立），非 404001 → 服务端 message', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item()] })
    const w = await mountView()
    mockedRemoveItem.mockRejectedValue(new ApiError('404001', 'not found zh'))
    await w.find('[data-testid="memory-row-delete"]').trigger('click')
    document.querySelector<HTMLButtonElement>('[data-testid="memory-delete-confirm"]')!.click()
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('该条记忆已不存在')
    // 非 404001 → 服务端 message 直达
    mockedToast.mockClear()
    mockedRemoveItem.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    await w.find('[data-testid="memory-row-delete"]').trigger('click')
    document.querySelector<HTMLButtonElement>('[data-testid="memory-delete-confirm"]')!.click()
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('网络异常，请稍后重试')
    w.unmount()
    mockedToast.mockClear()
  })

  it('400001 PII 直拒分支：添加/编辑失败 message=「含敏感信息，未保存」（契约钉值）→ 固定 i18n 词条 toast（零原文回显）；校验类 400001 → 服务端 message', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    mockedFetchItems.mockResolvedValue({ total: 0, items: [] })
    const w = await mountView()
    // PII 分支：契约 message 钉值判据
    await w.find('[data-testid="memory-add"]').trigger('click')
    const ta = document.querySelector<HTMLTextAreaElement>('[data-testid="memory-edit-textarea"]')!
    ta.value = '我的手机号是13800138000'
    ta.dispatchEvent(new Event('input', { bubbles: true }))
    await flushPromises()
    mockedAddItem.mockRejectedValue(new ApiError('400001', '含敏感信息，未保存'))
    document.querySelector<HTMLButtonElement>('[data-testid="memory-edit-submit"]')!.click()
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('含敏感信息，未保存')
    // PII 失败弹窗保留（可改文案重试）
    expect(document.querySelector('[data-testid="memory-edit-textarea"]')).not.toBeNull()
    // 校验类 400001（同码不同 message）→ 服务端 message 直达，不走 PII 词条
    mockedToast.mockClear()
    mockedAddItem.mockRejectedValue(new ApiError('400001', 'text 长度须为 1~500 字符'))
    document.querySelector<HTMLButtonElement>('[data-testid="memory-edit-submit"]')!.click()
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('text 长度须为 1~500 字符')
    w.unmount()
    mockedToast.mockClear()
  })

  it('403001 竞态兜底（§4.6 memory-api v1.12 补登，A21 GWT⑥）：弹窗在途总开关被关 → editItem 失败 403001 → 固定词条「记忆功能已关闭」toast（memoryDisabledTitle 复用）+ 弹窗保留可改后重试', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item()] })
    const w = await mountView()
    await w.find('[data-testid="memory-row-edit"]').trigger('click')
    const ta = document.querySelector<HTMLTextAreaElement>('[data-testid="memory-edit-textarea"]')!
    expect(ta.value).toBe('回答使用中文，代码注释用英文')
    // 竞态：弹窗打开期间 settings 开关被翻关 → PATCH items 403001（§5.3 message=「记忆功能已关闭」）
    mockedEditItem.mockRejectedValue(new ApiError('403001', '记忆功能已关闭'))
    document.querySelector<HTMLButtonElement>('[data-testid="memory-edit-submit"]')!.click()
    await flushPromises()
    expect(mockedEditItem).toHaveBeenCalledWith(MEM_A, { text: '回答使用中文，代码注释用英文', category: 'style' })
    expect(mockedToast).toHaveBeenCalledWith('记忆功能已关闭')
    // 弹窗保留（重开开关后可改文案重试——PII 直拒不关弹窗同款形态）
    expect(document.querySelector('[data-testid="memory-edit-textarea"]')).not.toBeNull()
    w.unmount()
    mockedToast.mockClear()
  })

  it('清空入口：开关区侧列「清空记忆」钮 → ClearConfirmModal；确认缺省 scope=auto 调 store.clearAll；scope=all 联动重载 profile', async () => {
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item()] })
    const w = await mountView()
    expect(w.find('[data-testid="memory-clear"]').exists()).toBe(true)
    await w.find('[data-testid="memory-clear"]').trigger('click')
    const dialog = document.querySelector('[role="alertdialog"][aria-label="清空记忆"]')
    expect(dialog).not.toBeNull()
    // 取消不调用
    document.querySelector<HTMLButtonElement>('[data-testid="thread-modal-close"]')!.click()
    await flushPromises()
    expect(mockedClearAll).not.toHaveBeenCalled()
    // 再开、缺省 auto 确认
    await w.find('[data-testid="memory-clear"]').trigger('click')
    const { clearAll } = await import('@/api/memory')
    vi.mocked(clearAll).mockResolvedValue({ deleted: 5 })
    document.querySelector<HTMLButtonElement>('[data-testid="memory-clear-submit"]')!.click()
    await flushPromises()
    expect(mockedClearAll).toHaveBeenCalledWith({ scope: 'auto' })
    // scope=auto 不联动画像——fetchProfile 仅 onMounted 首载一次
    expect(mockedFetchProfile).toHaveBeenCalledTimes(1)
    // scope=all 确认 → 联动重载 profile（§4.8 v1.6）
    await w.find('[data-testid="memory-clear"]').trigger('click')
    const allRadio = document.querySelector<HTMLInputElement>('[data-testid="memory-clear-scope-all"]')!
    allRadio.click()
    await flushPromises()
    document.querySelector<HTMLButtonElement>('[data-testid="memory-clear-submit"]')!.click()
    await flushPromises()
    expect(mockedClearAll).toHaveBeenLastCalledWith({ scope: 'all' })
    expect(mockedFetchProfile).toHaveBeenCalledTimes(2)
    w.unmount()
  })

  it('导出入口：开关区侧列「导出」钮（MemoryExportButton 承载，行为细节归组件测试）', async () => {
    const w = await mountView()
    expect(w.find('[data-testid="memory-export"]').exists()).toBe(true)
    w.unmount()
  })

  it('冲突区：conflicts 非空 → 冲突区渲染卡片（D9）；裁决成功 → conflicts 重载卡片消失 + 列表刷新；conflicts 空 → 区块不渲染', async () => {
    mockedLoadConflicts.mockResolvedValue({ total: 1, items: [conflict()] })
    const w = await mountView()
    const section = w.find('[data-testid="memory-conflict-section"]')
    expect(section.exists()).toBe(true)
    expect(w.find('[data-testid="memory-conflict-card"]').exists()).toBe(true)
    // 裁决（ConflictCard 非 Teleport——经 wrapper 触发）
    mockedResolveConflict.mockResolvedValue({ resolved: true })
    mockedLoadConflicts.mockResolvedValue({ total: 0, items: [] })
    await w.find('[data-testid="memory-conflict-submit"]').trigger('click')
    await flushPromises()
    expect(mockedResolveConflict).toHaveBeenCalledWith(MEM_B, { verdict: 'new' })
    expect(w.find('[data-testid="memory-conflict-section"]').exists()).toBe(false)
    // 列表刷新（裁决改写 validity 排序位）
    expect(mockedFetchItems).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0 }))
    w.unmount()

    const w2 = await mountView()
    expect(w2.find('[data-testid="memory-conflict-section"]').exists()).toBe(false)
    w2.unmount()
  })

  it('conflicts 拉取失败：toast 服务端 message（管理面显式呈现），页面其余区块照常', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    mockedLoadConflicts.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    const w = await mountView()
    expect(mockedToast).toHaveBeenCalledWith('网络异常，请稍后重试')
    expect(w.find('[data-testid="memory-conflict-section"]').exists()).toBe(false)
    expect(w.find('[data-testid="memory-view"]').exists()).toBe(true)
    w.unmount()
    mockedToast.mockClear()
  })
})

describe('MemoryView profile 编辑面（§4.11——f12 清偿：ProfileCard 编辑钮 + ProfileEditModal + 403001 双语义分支）', () => {
  const PROFILE_MD = '# 画像\n- 回答使用中文'

  /** profile_enabled=true 基座（A16 GWT#3 分支二/内容态共用；A21 GWT#6 承载面） */
  function profiled(partial: Partial<MemorySettings> = {}): void {
    mockedFetchSettings.mockResolvedValue(settings({ profile_enabled: true, ...partial }))
    mockedFetchProfile.mockResolvedValue({ markdown: PROFILE_MD, updated_at: '2026-12-08T08:00:00Z' })
    mockedFetchItems.mockResolvedValue({ total: 0, items: [] })
  }

  it('编辑钮可见性：已开启（空态/内容态）卡头编辑钮可见；未开启引导态无编辑钮（引导仅经开启 CTA——403001「画像功能未开启」为竞态防御分支）', async () => {
    profiled()
    mockedFetchProfile.mockResolvedValue({ markdown: '', updated_at: null })
    const emptyW = await mountView()
    expect(emptyW.find('[data-testid="profile-edit-cta"]').exists()).toBe(true)
    emptyW.unmount()

    profiled()
    const contentW = await mountView()
    const editBtn = contentW.find('[data-testid="profile-edit-cta"]')
    expect(editBtn.exists()).toBe(true)
    expect(editBtn.attributes('aria-label')).toBe('编辑画像')
    contentW.unmount()

    // 恢复缺省 settings（profile_enabled=false）——profiled() 的 mockResolvedValue 会跨 mount 持续
    mockedFetchSettings.mockResolvedValue(settings())
    mockedFetchProfile.mockResolvedValue({ markdown: '', updated_at: null })
    const lockedW = await mountView()
    expect(lockedW.find('[data-testid="profile-edit-cta"]').exists()).toBe(false)
    lockedW.unmount()
  })

  it('总开关关闭（memory_enabled=false）：编辑钮禁用（§4.11 403001 门控投影——添加钮/裁决钮同款先例；A21 GWT#6 尝试面=API 层拒绝）', async () => {
    profiled({ memory_enabled: false })
    const w = await mountView()
    expect(w.find('[data-testid="profile-edit-cta"]').attributes('disabled')).toBeDefined()
    w.unmount()
  })

  it('点击编辑钮 → ProfileEditModal 打开并预填既有 markdown；保存 → store.saveProfile({markdown}) + 弹窗关闭（卡片权威态即时更新）', async () => {
    profiled()
    const w = await mountView()
    await w.find('[data-testid="profile-edit-cta"]').trigger('click')
    const ta = document.querySelector<HTMLTextAreaElement>('[data-testid="profile-edit-textarea"]')!
    expect(ta).not.toBeNull()
    expect(ta.value).toBe(PROFILE_MD)
    const saved = { markdown: '更新后的画像', updated_at: '2026-12-10T08:00:00Z' }
    mockedSaveProfile.mockResolvedValue(saved)
    ta.value = '更新后的画像'
    ta.dispatchEvent(new Event('input', { bubbles: true }))
    await flushPromises()
    document.querySelector<HTMLButtonElement>('[data-testid="profile-edit-submit"]')!.click()
    await flushPromises()
    expect(mockedSaveProfile).toHaveBeenCalledWith({ markdown: '更新后的画像' })
    expect(document.querySelector('[data-testid="profile-edit-textarea"]')).toBeNull()
    // store 权威回写 → 卡片内容即时更新（saveProfile 内 profile.value=saved）
    expect(w.find('[data-testid="profile-content"]').exists()).toBe(true)
    w.unmount()
  })

  it('400001 PII 直拒分支：saveProfile 失败 message=「含敏感信息，未保存」→ 固定词条 toast + 弹窗保留可改后重试', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    profiled()
    const w = await mountView()
    await w.find('[data-testid="profile-edit-cta"]').trigger('click')
    mockedSaveProfile.mockRejectedValue(new ApiError('400001', '含敏感信息，未保存'))
    document.querySelector<HTMLButtonElement>('[data-testid="profile-edit-submit"]')!.click()
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('含敏感信息，未保存')
    expect(document.querySelector('[data-testid="profile-edit-textarea"]')).not.toBeNull()
    w.unmount()
    mockedToast.mockClear()
  })

  it('403001 双语义分支一（画像未开启，v1.6）：message=「画像功能未开启」→ 固定词条 toast + 弹窗保留', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    profiled()
    const w = await mountView()
    await w.find('[data-testid="profile-edit-cta"]').trigger('click')
    mockedSaveProfile.mockRejectedValue(new ApiError('403001', '画像功能未开启'))
    document.querySelector<HTMLButtonElement>('[data-testid="profile-edit-submit"]')!.click()
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('画像功能未开启')
    expect(mockedToast).not.toHaveBeenCalledWith('记忆功能已关闭')
    expect(document.querySelector('[data-testid="profile-edit-textarea"]')).not.toBeNull()
    w.unmount()
    mockedToast.mockClear()
  })

  it('403001 双语义分支二（总开关关闭）：message=「记忆功能已关闭」→ 固定词条 toast + 弹窗保留（A21 GWT#6 文案）', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    profiled()
    const w = await mountView()
    await w.find('[data-testid="profile-edit-cta"]').trigger('click')
    mockedSaveProfile.mockRejectedValue(new ApiError('403001', '记忆功能已关闭'))
    document.querySelector<HTMLButtonElement>('[data-testid="profile-edit-submit"]')!.click()
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('记忆功能已关闭')
    expect(document.querySelector('[data-testid="profile-edit-textarea"]')).not.toBeNull()
    w.unmount()
    mockedToast.mockClear()
  })

  it('其余错误（校验 400001/500001）→ 服务端 message 直达（§2 信封约定）', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    profiled()
    const w = await mountView()
    await w.find('[data-testid="profile-edit-cta"]').trigger('click')
    mockedSaveProfile.mockRejectedValue(new ApiError('400001', 'markdown 长度须为 1~2000 字符'))
    document.querySelector<HTMLButtonElement>('[data-testid="profile-edit-submit"]')!.click()
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('markdown 长度须为 1~2000 字符')
    w.unmount()
    mockedToast.mockClear()
  })
})

describe('MemoryView 抽取任务列表（批次 6 D13，§4.12~4.14 消费面——b3 挂账#7 核销）', () => {
  it('任务区渲染：job 行 + 状态徽标 + 触发类型 + 元数据 + 手动触发钮（aria-label「立即整理」）', async () => {
    mockedLoadJobs.mockResolvedValue({
      total: 2,
      items: [
        job(),
        job({
          job_id: '5e2d9a6b-0000-4000-8000-000000000002',
          trigger_type: 'manual',
          status: 'failed',
          applied_count: 0,
          fail_reason: 'LLM 超时',
          usage: null,
          finished_at: '2026-11-02T10:00:00Z',
        }),
      ],
    })
    const w = await mountView()
    const section = w.find('[data-testid="memory-jobs-section"]')
    expect(section.exists()).toBe(true)
    expect(section.text()).toContain('抽取任务')
    expect(w.find('[data-testid="memory-jobs-empty"]').exists()).toBe(false)
    const rowA = w.find('[data-testid="memory-job-row-5e2d9a6b-0000-4000-8000-000000000001"]')
    expect(rowA.exists()).toBe(true)
    expect(rowA.text()).toContain('已完成')
    expect(rowA.text()).toContain('会话空闲')
    expect(rowA.text()).toContain('输入 6 轮')
    expect(rowA.text()).toContain('写入 3 条')
    // FE-2：cost_usd 恒 null（M2 先例）→ 仅 tokens 段、无成本尾段
    expect(rowA.text()).toContain('18400 tokens')
    expect(rowA.text()).not.toContain('$')
    const triggerA = rowA.find('[data-testid="memory-job-trigger-5e2d9a6b-0000-4000-8000-000000000001"]')
    expect(triggerA.exists()).toBe(true)
    expect(triggerA.attributes('aria-label')).toBe('立即整理')
    const rowB = w.find('[data-testid="memory-job-row-5e2d9a6b-0000-4000-8000-000000000002"]')
    expect(rowB.text()).toContain('失败')
    expect(rowB.text()).toContain('手动')
    expect(rowB.text()).toContain('LLM 超时')
    w.unmount()
  })

  it('usage 双零键形态（FE-2 防御面）：total_tokens=null & cost_usd=null → usage 元数据段整段不渲染（零占位）', async () => {
    mockedLoadJobs.mockResolvedValue({
      total: 1,
      items: [job({ usage: { total_tokens: null, cost_usd: null } })],
    })
    const w = await mountView()
    const rowA = w.find('[data-testid="memory-job-row-5e2d9a6b-0000-4000-8000-000000000001"]')
    expect(rowA.exists()).toBe(true)
    expect(rowA.text()).not.toContain('tokens ·')
    expect(rowA.text()).not.toContain('18400')
    w.unmount()
  })

  it('空态：loadJobs total=0 → 「暂无抽取任务」（空态注册面 memory.jobsEmpty；区块头恒渲染）', async () => {
    const w = await mountView()
    expect(w.find('[data-testid="memory-jobs-section"]').exists()).toBe(true)
    const empty = w.find('[data-testid="memory-jobs-empty"]')
    expect(empty.exists()).toBe(true)
    expect(empty.text()).toContain('暂无抽取任务')
    w.unmount()
  })

  it('applied 折叠展示：completed 行展开 → jobDetail 调用 + applied 条目（op 徽标 + key + reason）；收起不重复请求', async () => {
    mockedLoadJobs.mockResolvedValue({ total: 1, items: [job()] })
    const detail: ExtractionJobDetail = {
      ...job(),
      applied: [
        { op: 'add', key: 'style:回答语言', reason: '显式指令（置信 1.0）' },
        { op: 'update', key: 'fact:主力框架', reason: 'superseded_by=0b1f3a2e-0000-4000-8000-000000000009' },
      ],
      input_turn_ids: ['c31b9d74-0000-4000-8000-000000000001'],
    }
    mockedJobDetail.mockResolvedValue(detail)
    const w = await mountView()
    expect(mockedJobDetail).not.toHaveBeenCalled()
    await w.find('[data-testid="memory-job-applied-toggle-5e2d9a6b-0000-4000-8000-000000000001"]').trigger('click')
    await flushPromises()
    expect(mockedJobDetail).toHaveBeenCalledWith('5e2d9a6b-0000-4000-8000-000000000001')
    const panel = w.find('[data-testid="memory-job-applied-5e2d9a6b-0000-4000-8000-000000000001"]')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('写入明细')
    expect(panel.text()).toContain('新增')
    expect(panel.text()).toContain('style:回答语言')
    expect(panel.text()).toContain('显式指令（置信 1.0）')
    expect(panel.text()).toContain('更新')
    expect(panel.text()).toContain('superseded_by=0b1f3a2e-0000-4000-8000-000000000009')
    // 再次点击 = 收起（不重复请求详情）
    await w.find('[data-testid="memory-job-applied-toggle-5e2d9a6b-0000-4000-8000-000000000001"]').trigger('click')
    await flushPromises()
    expect(mockedJobDetail).toHaveBeenCalledTimes(1)
    w.unmount()
  })

  it('applied=null（pending/running 期）→ 展开显示「本轮无写入」，不渲染 op 行', async () => {
    mockedLoadJobs.mockResolvedValue({ total: 1, items: [job({ status: 'running', applied_count: 0 })] })
    mockedJobDetail.mockResolvedValue({ ...job({ status: 'running', applied_count: 0 }), applied: null, input_turn_ids: [] })
    const w = await mountView()
    await w.find('[data-testid="memory-job-applied-toggle-5e2d9a6b-0000-4000-8000-000000000001"]').trigger('click')
    await flushPromises()
    const panel = w.find('[data-testid="memory-job-applied-5e2d9a6b-0000-4000-8000-000000000001"]')
    expect(panel.text()).toContain('本轮无写入')
    w.unmount()
  })

  it('手动触发成功：触发钮 → triggerJob(thread_id) → 成功 toast「已开始整理该会话记忆」+ 任务列表重载', async () => {
    mockedLoadJobs.mockResolvedValue({ total: 1, items: [job()] })
    const w = await mountView()
    expect(mockedLoadJobs).toHaveBeenCalledTimes(1)
    mockedTriggerJob.mockResolvedValue({ job_id: '5e2d9a6b-0000-4000-8000-000000000009', status: 'pending' })
    await w.find('[data-testid="memory-job-trigger-5e2d9a6b-0000-4000-8000-000000000001"]').trigger('click')
    await flushPromises()
    expect(mockedTriggerJob).toHaveBeenCalledWith(THREAD_ID)
    const { toast } = await import('@/composables/toast')
    expect(vi.mocked(toast)).toHaveBeenCalledWith('已开始整理该会话记忆')
    expect(mockedLoadJobs).toHaveBeenCalledTimes(2)
    w.unmount()
  })

  it('409004 冲突分支：triggerJob 失败该码 → store 固定词条 toast「该会话已有进行中的整理任务」，不重载列表不上抛视图 message', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    mockedLoadJobs.mockResolvedValue({ total: 1, items: [job()] })
    const w = await mountView()
    mockedTriggerJob.mockRejectedValue(new ApiError('409004', '该线程已有进行中的记忆抽取任务'))
    await w.find('[data-testid="memory-job-trigger-5e2d9a6b-0000-4000-8000-000000000001"]').trigger('click')
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('该会话已有进行中的整理任务')
    expect(mockedToast).not.toHaveBeenCalledWith('该线程已有进行中的记忆抽取任务')
    expect(mockedLoadJobs).toHaveBeenCalledTimes(1) // 冲突态不重载（列表内容未变）
    w.unmount()
    mockedToast.mockClear()
  })

  it('403001 关闭态分支：triggerJob 失败该码 → 固定词条警示「记忆功能已关闭」；memory_enabled=false 时触发钮禁用（门控投影）', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    mockedLoadJobs.mockResolvedValue({ total: 1, items: [job()] })
    const w = await mountView()
    mockedTriggerJob.mockRejectedValue(new ApiError('403001', '记忆功能已关闭'))
    await w.find('[data-testid="memory-job-trigger-5e2d9a6b-0000-4000-8000-000000000001"]').trigger('click')
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('记忆功能已关闭')
    w.unmount()
    mockedToast.mockClear()

    // 门控投影：总开关关闭 → 触发钮禁用（§4.14 403001 触发面禁用投影——添加钮同款先例）
    mockedFetchSettings.mockResolvedValue(settings({ memory_enabled: false }))
    const w2 = await mountView()
    const trigger2 = w2.find('[data-testid="memory-job-trigger-5e2d9a6b-0000-4000-8000-000000000001"]')
    expect(trigger2.attributes('disabled')).toBeDefined()
    w2.unmount()
  })

  it('loadJobs 失败：toast 服务端 message（管理面显式呈现——conflicts 同款），页面其余区块照常', async () => {
    const { toast } = await import('@/composables/toast')
    const mockedToast = vi.mocked(toast)
    mockedLoadJobs.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    const w = await mountView()
    expect(mockedToast).toHaveBeenCalledWith('网络异常，请稍后重试')
    expect(w.find('[data-testid="memory-view"]').exists()).toBe(true)
    w.unmount()
    mockedToast.mockClear()
  })
})
