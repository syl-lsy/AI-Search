/**
 * test/unit/memory-store.test.ts — memoryStore（frontend-api.md §4 memoryStore 行 v1.51 P0 面）。
 * settings 读写（loadSettings/toggle）/条目列表分页（fetch/goToPage 页码状态机）/profile（loadProfile）
 * 四动作只读子集；api 全经 src/api/memory.ts 唯一出口（store 层 mock 断言走模块函数；
 * URL/method/信封契约归 integration memory-api.test.ts）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import * as memoryApi from '@/api/memory'
import { useMemoryStore } from '@/stores/memory'
import type { MemoryItem, MemoryProfile, MemorySettings } from '@/types/api'

vi.mock('@/api/memory', () => ({
  fetchSettings: vi.fn(),
  updateSettings: vi.fn(),
  fetchItems: vi.fn(),
  fetchMemory: vi.fn(),
  fetchProfile: vi.fn(),
}))

const mockedFetchSettings = vi.mocked(memoryApi.fetchSettings)
const mockedUpdateSettings = vi.mocked(memoryApi.updateSettings)
const mockedFetchItems = vi.mocked(memoryApi.fetchItems)
const mockedFetchProfile = vi.mocked(memoryApi.fetchProfile)

const MEM_ID = '0b1f3a2e-0000-4000-8000-000000000001'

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
    memory_id: MEM_ID,
    text: '回答使用中文，代码注释用英文',
    category: 'style',
    origin: 'explicit',
    confidence: 1.0,
    importance: 1.0,
    score_eff: null,
    validity: 'current',
    superseded_by: null,
    thread_id: '7d2f0a1e-0000-4000-8000-000000000001',
    turn_id: 'c31b9d74-0000-4000-8000-000000000001',
    effective_at: null,
    expires_at: null,
    usage_count: 3,
    last_accessed_at: '2026-11-01T09:00:00Z',
    created_at: '2026-10-28T10:12:00Z',
    updated_at: '2026-10-28T10:12:00Z',
    ...partial,
  }
}

const PAGE_SIZE = 50

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('memoryStore.loadSettings（§4.1）', () => {
  it('成功：settings 三键就位（profile_enabled 缺省态 false），settingsLoading 收口', async () => {
    mockedFetchSettings.mockResolvedValue(settings())
    const store = useMemoryStore()
    expect(store.settings).toBeNull()
    const p = store.loadSettings()
    expect(store.settingsLoading).toBe(true)
    await p
    await flushPromises()
    expect(store.settingsLoading).toBe(false)
    expect(store.settings).toEqual(settings())
    expect(mockedFetchSettings).toHaveBeenCalledTimes(1)
  })

  it('失败：ApiError 上抛（视图 toast 服务端 message），settings 保持 null', async () => {
    mockedFetchSettings.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    const store = useMemoryStore()
    await expect(store.loadSettings()).rejects.toThrow('网络异常，请稍后重试')
    await flushPromises()
    expect(store.settingsLoading).toBe(false)
    expect(store.settings).toBeNull()
  })
})

describe('memoryStore.toggle（§4.2：PUT 至少一字段；乐观更新+失败回滚）', () => {
  it('成功：乐观翻转 + PUT {key:next} 单字段体 + 响应权威回写（updated_at 随响应）', async () => {
    mockedFetchSettings.mockResolvedValue(settings())
    const store = useMemoryStore()
    await store.loadSettings()
    mockedUpdateSettings.mockResolvedValue(settings({ memory_enabled: false, updated_at: '2026-12-05T00:00:00Z' }))

    await store.toggle('memory_enabled')

    expect(mockedUpdateSettings).toHaveBeenCalledTimes(1)
    expect(mockedUpdateSettings).toHaveBeenCalledWith({ memory_enabled: false })
    expect(store.settings?.memory_enabled).toBe(false)
    expect(store.settings?.updated_at).toBe('2026-12-05T00:00:00Z')
    expect(store.toggling('memory_enabled')).toBe(false)
  })

  it('开启 profile_enabled：PUT {profile_enabled:true}（REQ-068 L2 opt-in）', async () => {
    mockedFetchSettings.mockResolvedValue(settings())
    const store = useMemoryStore()
    await store.loadSettings()
    mockedUpdateSettings.mockResolvedValue(settings({ profile_enabled: true }))

    await store.toggle('profile_enabled')

    expect(mockedUpdateSettings).toHaveBeenCalledWith({ profile_enabled: true })
    expect(store.settings?.profile_enabled).toBe(true)
  })

  it('失败：400001 兜底回滚（settings 恢复原值）+ ApiError 上抛（视图 toast 服务端 message）', async () => {
    mockedFetchSettings.mockResolvedValue(settings({ profile_enabled: false }))
    const store = useMemoryStore()
    await store.loadSettings()
    mockedUpdateSettings.mockRejectedValue(new ApiError('400001', '请求参数错误'))

    await expect(store.toggle('profile_enabled')).rejects.toThrow('请求参数错误')

    expect(store.settings?.profile_enabled).toBe(false)
    expect(store.toggling('profile_enabled')).toBe(false)
  })

  it('防重入：在途开关再点 no-op（不发第二个 PUT）', async () => {
    mockedFetchSettings.mockResolvedValue(settings())
    const store = useMemoryStore()
    await store.loadSettings()
    let resolvePut!: (v: MemorySettings) => void
    mockedUpdateSettings.mockReturnValue(
      new Promise<MemorySettings>((resolve) => {
        resolvePut = resolve
      }),
    )

    const first = store.toggle('implicit_learning_enabled')
    expect(store.toggling('implicit_learning_enabled')).toBe(true)
    await store.toggle('implicit_learning_enabled') // 在途 no-op
    expect(mockedUpdateSettings).toHaveBeenCalledTimes(1)

    resolvePut(settings({ implicit_learning_enabled: false }))
    await first
    expect(store.settings?.implicit_learning_enabled).toBe(false)
  })

  it('settings 未加载：toggle no-op 不发请求', async () => {
    const store = useMemoryStore()
    await store.toggle('memory_enabled')
    expect(mockedUpdateSettings).not.toHaveBeenCalled()
  })
})

describe('memoryStore.fetch / goToPage（§4.3 分页状态机：页码整页替换）', () => {
  it('fetch 首屏：GET limit=50&offset=0 → items/total 就位，loadingItems 收口', async () => {
    const rows = Array.from({ length: 2 }, (_, i) => item({ memory_id: `0b1f3a2e-0000-4000-8000-00000000000${i + 1}` }))
    mockedFetchItems.mockResolvedValue({ total: 2, items: rows })
    const store = useMemoryStore()
    const p = store.fetch()
    expect(store.loadingItems).toBe(true)
    await p
    await flushPromises()
    expect(store.loadingItems).toBe(false)
    expect(mockedFetchItems).toHaveBeenCalledWith({ limit: PAGE_SIZE, offset: 0 })
    expect(store.items).toHaveLength(2)
    expect(store.itemsTotal).toBe(2)
    expect(store.currentPage).toBe(1)
    expect(store.itemsError).toBeNull()
  })

  it('goToPage 翻页：offset=(page-1)*50 整页替换 + currentPage 推进', async () => {
    mockedFetchItems.mockResolvedValue({ total: 60, items: [item()] })
    const store = useMemoryStore()
    await store.fetch()

    mockedFetchItems.mockResolvedValue({ total: 60, items: [item({ memory_id: MEM_ID, text: '第 2 页条目' })] })
    await store.goToPage(2)

    expect(mockedFetchItems).toHaveBeenLastCalledWith({ limit: PAGE_SIZE, offset: PAGE_SIZE })
    expect(store.currentPage).toBe(2)
    expect(store.items[0]?.text).toBe('第 2 页条目')
    expect(store.totalPages).toBe(2)
  })

  it('goToPage 边界钳制：负数/0 → 第 1 页；超末页 → 末页；同页 no-op 不发请求', async () => {
    mockedFetchItems.mockResolvedValue({ total: 60, items: [item()] })
    const store = useMemoryStore()
    await store.fetch()
    const callsAfterFetch = mockedFetchItems.mock.calls.length

    await store.goToPage(0)
    expect(store.currentPage).toBe(1)

    await store.goToPage(99)
    expect(store.currentPage).toBe(2) // 末页钳制（total=60 → 2 页）

    await store.goToPage(2) // 同页 no-op
    expect(mockedFetchItems.mock.calls.length).toBe(callsAfterFetch + 1) // 只多 goToPage(99) 一次
  })

  it('goToPage 失败：itemsError 记录 + ApiError 上抛 + currentPage 回退原页（视图错误条呈现，不 toast 双报）', async () => {
    mockedFetchItems.mockResolvedValue({ total: 150, items: [item()] }) // 3 页
    const store = useMemoryStore()
    await store.fetch()
    // 跨页失败构造：先成功翻到第 2 页，再让翻第 3 页失败
    await store.goToPage(2)
    mockedFetchItems.mockRejectedValueOnce(new ApiError('500001', '网络异常，请稍后重试'))
    await expect(store.goToPage(3)).rejects.toThrow('网络异常，请稍后重试')
    expect(store.itemsError).toBe('网络异常，请稍后重试')
    expect(store.currentPage).toBe(2) // 回退原页
    expect(store.items).toHaveLength(1) // 列表内容保持第 2 页
  })

  it('fetch 失败：itemsError 记录（视图渲染 err-panel+重试），items 清空', async () => {
    mockedFetchItems.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    const store = useMemoryStore()
    await expect(store.fetch()).rejects.toThrow('网络异常，请稍后重试')
    expect(store.itemsError).toBe('网络异常，请稍后重试')
    expect(store.items).toEqual([])
    expect(store.loadingItems).toBe(false)
  })
})

describe('memoryStore.loadProfile（§4.10 空文档占位）', () => {
  it('成功：空文档占位（markdown="" 且 updated_at=null = 尚未生成）', async () => {
    const empty: MemoryProfile = { markdown: '', updated_at: null }
    mockedFetchProfile.mockResolvedValue(empty)
    const store = useMemoryStore()
    await store.loadProfile()
    expect(store.profile).toEqual(empty)
    expect(store.profileLoading).toBe(false)
  })

  it('失败：ApiError 上抛（视图 toast），profileLoading 收口', async () => {
    mockedFetchProfile.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    const store = useMemoryStore()
    await expect(store.loadProfile()).rejects.toThrow('网络异常，请稍后重试')
    expect(store.profile).toBeNull()
    expect(store.profileLoading).toBe(false)
  })
})
