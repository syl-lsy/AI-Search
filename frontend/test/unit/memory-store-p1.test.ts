/**
 * test/unit/memory-store-p1.test.ts — memoryStore P1 写面（frontend-api.md §4 memoryStore 行
 * v1.52 收编定名八动作：addItem/editItem/removeItem/clearAll/exportMemory/restoreItem/
 * loadConflicts/resolveConflict；saveProfile 同批落九函数族登记面。挂账#8 核销：
 * docs/m5-b3-delivery-20261205.md §六.8）。
 *
 * api 全经 src/api/memory.ts 唯一出口（store 层 mock 断言走模块函数；URL/method/信封契约
 * 归 integration memory-api.test.ts）。错误语义对齐批次 3 既有 400001 兜底形态：
 * 写失败 ApiError 上抛（视图 toast 服务端 message）——P1 为「写成功 → 权威回写/刷新」形态，
 * 无乐观投影可回滚（唯一乐观面 settings/toggle 属 P0 既有）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import * as memoryApi from '@/api/memory'
import { useMemoryStore } from '@/stores/memory'
import type { ExtractionJob, ExtractionJobDetail, MemoryConflictItem, MemoryItem, MemoryProfile } from '@/types/api'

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

const mockedAddItem = vi.mocked(memoryApi.addItem)
const mockedEditItem = vi.mocked(memoryApi.editItem)
const mockedRemoveItem = vi.mocked(memoryApi.removeItem)
const mockedClearAll = vi.mocked(memoryApi.clearAll)
const mockedExportMemory = vi.mocked(memoryApi.exportMemory)
const mockedRestoreItem = vi.mocked(memoryApi.restoreItem)
const mockedLoadConflicts = vi.mocked(memoryApi.loadConflicts)
const mockedResolveConflict = vi.mocked(memoryApi.resolveConflict)
const mockedLoadJobs = vi.mocked(memoryApi.loadJobs)
const mockedJobDetail = vi.mocked(memoryApi.jobDetail)
const mockedTriggerJob = vi.mocked(memoryApi.triggerJob)
const mockedFetchItems = vi.mocked(memoryApi.fetchItems)
const mockedFetchProfile = vi.mocked(memoryApi.fetchProfile)

const MEM_A = '0b1f3a2e-0000-4000-8000-000000000001'
const MEM_B = '0b1f3a2e-0000-4000-8000-000000000002'
const NEW_BLOB = new Blob(['{}'], { type: 'application/json' })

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
    thread_id: null,
    turn_id: null,
    effective_at: null,
    expires_at: null,
    usage_count: 3,
    last_accessed_at: null,
    created_at: '2026-10-28T10:12:00Z',
    updated_at: '2026-10-28T10:12:00Z',
    ...partial,
  }
}

function conflict(partial: Partial<MemoryConflictItem> = {}): MemoryConflictItem {
  return {
    memory_id: MEM_B,
    text_head: '用户讨厌喝咖啡（≤80 字符）',
    against: { memory_id: MEM_A, text_head: '用户喜欢喝咖啡' },
    review: { created_at: '2026-12-01T08:00:00Z', deadline: '2026-12-08T08:00:00Z' },
    policy: 'hybrid',
    ...partial,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  mockedFetchItems.mockResolvedValue({ total: 0, items: [] })
  mockedLoadConflicts.mockResolvedValue({ total: 0, items: [] })
})

describe('memoryStore.addItem（§4.5 手工添加）', () => {
  it('成功：POST 请求体透传 → 返回新条目 → 列表回第 1 页刷新（新条目落首屏）', async () => {
    const store = useMemoryStore()
    await store.fetch()
    const created = item({ memory_id: MEM_B, text: '我的部署环境是 macOS + Docker Desktop', origin: 'user_manual' })
    mockedAddItem.mockResolvedValue(created)
    // 添加后的列表刷新返回含新条目的服务端权威页（回第 1 页 offset=0）
    mockedFetchItems.mockResolvedValue({ total: 1, items: [created] })

    const result = await store.addItem({ text: '我的部署环境是 macOS + Docker Desktop', category: 'fact' })

    expect(mockedAddItem).toHaveBeenCalledWith({ text: '我的部署环境是 macOS + Docker Desktop', category: 'fact' })
    expect(result).toEqual(created)
    expect(mockedFetchItems).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0 }))
    expect(store.items).toContainEqual(created)
  })

  it('400001 PII 直拒：ApiError 上抛（视图固定词条 toast），列表不变（无乐观插入）', async () => {
    const store = useMemoryStore()
    await store.fetch()
    const before = [...store.items]
    mockedAddItem.mockRejectedValue(new ApiError('400001', '含敏感信息，未保存'))

    await expect(store.addItem({ text: '我的手机号是13800138000', category: 'fact' })).rejects.toThrow('含敏感信息，未保存')
    expect(store.items).toEqual(before)
  })
})

describe('memoryStore.editItem（§4.6 编辑，origin→user_edit）', () => {
  it('成功：PATCH 透传 → 响应权威替换 items 中对应条', async () => {
    const store = useMemoryStore()
    mockedFetchItems.mockResolvedValue({ total: 2, items: [item(), item({ memory_id: MEM_B, text: '旧文本' })] })
    await store.fetch()
    const edited = item({ text: '新文本', origin: 'user_edit' })
    mockedEditItem.mockResolvedValue(edited)

    const result = await store.editItem(MEM_A, { text: '新文本' })

    expect(mockedEditItem).toHaveBeenCalledWith(MEM_A, { text: '新文本' })
    expect(result).toEqual(edited)
    expect(store.items.find((x) => x.memory_id === MEM_A)).toEqual(edited)
  })

  it('404001：ApiError 上抛（视图 goneToast 分支），列表不变', async () => {
    const store = useMemoryStore()
    await store.fetch()
    mockedEditItem.mockRejectedValue(new ApiError('404001', '该记忆不存在'))
    await expect(store.editItem(MEM_A, { text: 'x' })).rejects.toThrow('该记忆不存在')
    expect(store.items).toHaveLength(0)
  })
})

describe('memoryStore.removeItem（§4.7 物理删除）', () => {
  it('成功：条目移除 + total 递减 + 当前页刷新', async () => {
    const store = useMemoryStore()
    mockedFetchItems.mockResolvedValue({ total: 2, items: [item(), item({ memory_id: MEM_B })] })
    await store.fetch()
    mockedRemoveItem.mockResolvedValue({ deleted: true })
    // 删除后的当前页刷新返回服务端权威页（MEM_A 已物理删除）
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item({ memory_id: MEM_B })] })

    await store.removeItem(MEM_A)

    expect(mockedRemoveItem).toHaveBeenCalledWith(MEM_A)
    expect(store.items.find((x) => x.memory_id === MEM_A)).toBeUndefined()
    expect(store.items).toHaveLength(1)
  })

  it('404001：ApiError 上抛（视图 goneToast），列表不变', async () => {
    const store = useMemoryStore()
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item()] })
    await store.fetch()
    mockedRemoveItem.mockRejectedValue(new ApiError('404001', '不存在'))
    await expect(store.removeItem(MEM_A)).rejects.toThrow('不存在')
    expect(store.items).toHaveLength(1)
  })
})

describe('memoryStore.clearAll（§4.8 清空；scope=all 联动清 profile）', () => {
  it('scope=auto：POST 透传 + 列表刷新；不重载 profile', async () => {
    const store = useMemoryStore()
    await store.fetch()
    mockedClearAll.mockResolvedValue({ deleted: 23 })

    const result = await store.clearAll({ scope: 'auto' })

    expect(mockedClearAll).toHaveBeenCalledWith({ scope: 'auto' })
    expect(result).toEqual({ deleted: 23 })
    expect(mockedFetchProfile).not.toHaveBeenCalled()
  })

  it('scope=all：联动重载 profile（§4.8 v1.6 联动清空画像 → 前端同步权威态）', async () => {
    const store = useMemoryStore()
    await store.fetch()
    mockedClearAll.mockResolvedValue({ deleted: 23 })
    const cleared: MemoryProfile = { markdown: '', updated_at: null }
    mockedFetchProfile.mockResolvedValue(cleared)

    await store.clearAll({ scope: 'all' })

    expect(mockedClearAll).toHaveBeenCalledWith({ scope: 'all' })
    expect(mockedFetchProfile).toHaveBeenCalledTimes(1)
    expect(store.profile).toEqual(cleared)
  })

  it('失败：ApiError 上抛（视图 toast 服务端 message）', async () => {
    const store = useMemoryStore()
    mockedClearAll.mockRejectedValue(new ApiError('400001', 'scope 非法'))
    await expect(store.clearAll({ scope: 'auto' })).rejects.toThrow('scope 非法')
  })
})

describe('memoryStore.exportMemory（§4.9 导出，FileResponse 不走信封）', () => {
  it('透传 Blob（下载保存由组件承载）', async () => {
    const store = useMemoryStore()
    mockedExportMemory.mockResolvedValue(NEW_BLOB)
    const result = await store.exportMemory()
    expect(mockedExportMemory).toHaveBeenCalledTimes(1)
    expect(result).toBe(NEW_BLOB)
  })

  it('失败：ApiError 上抛（视图 toast 服务端 message）', async () => {
    const store = useMemoryStore()
    mockedExportMemory.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    await expect(store.exportMemory()).rejects.toThrow('网络异常，请稍后重试')
  })
})

describe('memoryStore.restoreItem（§4.15 恢复）', () => {
  it('成功：POST 透传 + 当前页刷新（恢复改写 validity/updated_at 排序位）', async () => {
    const store = useMemoryStore()
    mockedFetchItems.mockResolvedValue({ total: 1, items: [item({ validity: 'superseded' })] })
    await store.fetch()
    const restored = item({ validity: 'current' })
    mockedRestoreItem.mockResolvedValue(restored)

    const result = await store.restoreItem(MEM_A)

    expect(mockedRestoreItem).toHaveBeenCalledWith(MEM_A)
    expect(result).toEqual(restored)
    expect(mockedFetchItems).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0 }))
  })

  it('400001（current 条目无可恢复态）：ApiError 上抛', async () => {
    const store = useMemoryStore()
    mockedRestoreItem.mockRejectedValue(new ApiError('400001', '该条目无可恢复态'))
    await expect(store.restoreItem(MEM_A)).rejects.toThrow('该条目无可恢复态')
  })
})

describe('memoryStore.loadConflicts / resolveConflict（§4.16/4.17 冲突裁决 HITL）', () => {
  it('loadConflicts：GET 透传（status 缺省 pending）→ conflicts 就位', async () => {
    const store = useMemoryStore()
    const rows = [conflict()]
    mockedLoadConflicts.mockResolvedValue({ total: 1, items: rows })

    await store.loadConflicts()

    expect(mockedLoadConflicts).toHaveBeenCalledWith(undefined)
    expect(store.conflicts).toEqual(rows)
    expect(store.conflictsLoading).toBe(false)
  })

  it('loadConflicts 失败：ApiError 上抛（视图 toast），conflictsLoading 收口', async () => {
    const store = useMemoryStore()
    mockedLoadConflicts.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    await expect(store.loadConflicts()).rejects.toThrow('网络异常，请稍后重试')
    expect(store.conflictsLoading).toBe(false)
  })

  it('resolveConflict 成功：verdict+note 透传 → conflicts 重载 + 列表刷新（提交后本卡消失、列表即时刷新）', async () => {
    const store = useMemoryStore()
    mockedLoadConflicts.mockResolvedValueOnce({ total: 1, items: [conflict()] })
    await store.loadConflicts()
    mockedResolveConflict.mockResolvedValue({ resolved: true })
    mockedLoadConflicts.mockResolvedValueOnce({ total: 0, items: [] })

    await store.resolveConflict(MEM_B, { verdict: 'new', note: '以新为准' })

    expect(mockedResolveConflict).toHaveBeenCalledWith(MEM_B, { verdict: 'new', note: '以新为准' })
    expect(store.conflicts).toEqual([])
    expect(mockedFetchItems).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0 }))
  })

  it('resolveConflict 失败：ApiError 上抛（卡片保留可重试），conflicts 不清空', async () => {
    const store = useMemoryStore()
    mockedLoadConflicts.mockResolvedValue({ total: 1, items: [conflict()] })
    await store.loadConflicts()
    mockedResolveConflict.mockRejectedValue(new ApiError('400001', 'verdict 非法'))
    await expect(store.resolveConflict(MEM_B, { verdict: 'new' })).rejects.toThrow('verdict 非法')
    expect(store.conflicts).toHaveLength(1)
  })
})

describe('memoryStore.saveProfile（§4.11 profile 编辑——九函数族登记面）', () => {
  it('成功：PUT 透传 → profile 权威回写', async () => {
    const store = useMemoryStore()
    const saved: MemoryProfile = { markdown: '# 画像', updated_at: '2026-12-07T00:00:00Z' }
    vi.mocked(memoryApi.saveProfile).mockResolvedValue(saved)

    await store.saveProfile({ markdown: '# 画像' })

    expect(memoryApi.saveProfile).toHaveBeenCalledWith({ markdown: '# 画像' })
    expect(store.profile).toEqual(saved)
  })

  it('403001（画像功能未开启）/400001：ApiError 上抛（视图 toast 服务端 message）', async () => {
    const store = useMemoryStore()
    vi.mocked(memoryApi.saveProfile).mockRejectedValue(new ApiError('403001', '画像功能未开启'))
    await expect(store.saveProfile({ markdown: 'x' })).rejects.toThrow('画像功能未开启')
  })
})

describe('memoryStore 抽取任务族（§4.12~4.14，v1.53 批次 6——b3 挂账#7 核销）', () => {
  const THREAD = '7d2f0a1e-0000-4000-8000-000000000001'
  const JOB_ID = '5e2d9a6b-0000-4000-8000-000000000001'

  function job(partial: Partial<ExtractionJob> = {}): ExtractionJob {
    return {
      job_id: JOB_ID,
      thread_id: THREAD,
      trigger_type: 'thread_idle',
      status: 'completed',
      input_turn_count: 6,
      applied_count: 3,
      fail_reason: null,
      // 真实后端形态（FE-2）：MemoryJobUsage{total_tokens: int|None, cost_usd 恒 null}
      usage: { total_tokens: 18400, cost_usd: null },
      started_at: '2026-11-01T09:05:00Z',
      finished_at: '2026-11-01T09:05:24Z',
      created_at: '2026-11-01T09:05:00Z',
      ...partial,
    }
  }

  it('loadJobs：query 透传（缺省 limit=50&offset=0 形态由 api 层承载）→ jobs/jobsTotal 就位 + jobsLoading 收口', async () => {
    const store = useMemoryStore()
    const rows = [job()]
    mockedLoadJobs.mockResolvedValue({ total: 1, items: rows })

    await store.loadJobs({ status: 'completed' })

    expect(mockedLoadJobs).toHaveBeenCalledWith({ status: 'completed' })
    expect(store.jobs).toEqual(rows)
    expect(store.jobsTotal).toBe(1)
    expect(store.jobsLoading).toBe(false)
  })

  it('loadJobs 失败：ApiError 上抛（视图 toast 服务端 message）', async () => {
    const store = useMemoryStore()
    mockedLoadJobs.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    await expect(store.loadJobs()).rejects.toThrow('网络异常，请稍后重试')
    expect(store.jobsLoading).toBe(false)
  })

  it('jobDetail：jobId 透传委托（applied/input_turn_ids 详情面）', async () => {
    const store = useMemoryStore()
    const detail: ExtractionJobDetail = { ...job(), applied: [{ op: 'add', key: 'k', reason: 'r' }], input_turn_ids: ['c31b9d74-0000-4000-8000-000000000001'] }
    mockedJobDetail.mockResolvedValue(detail)

    const result = await store.jobDetail(JOB_ID)

    expect(mockedJobDetail).toHaveBeenCalledWith(JOB_ID)
    expect(result).toEqual(detail)
  })

  it('triggerJob 成功：threadId 透传 → 成功 toast「已开始整理该会话记忆」+ 任务列表重载 + 返回 201 data', async () => {
    const { toast } = await import('@/composables/toast')
    const store = useMemoryStore()
    mockedTriggerJob.mockResolvedValue({ job_id: JOB_ID, status: 'pending' })

    const result = await store.triggerJob(THREAD)

    expect(mockedTriggerJob).toHaveBeenCalledWith(THREAD)
    expect(result).toEqual({ job_id: JOB_ID, status: 'pending' })
    expect(vi.mocked(toast)).toHaveBeenCalledWith('已开始整理该会话记忆')
    expect(mockedLoadJobs).toHaveBeenCalled() // 触发后列表重载（pending 行即时可见）
  })

  it('triggerJob 409004 冲突：固定词条 toast「该会话已有进行中的整理任务」，不重载列表、返回 null 不上抛', async () => {
    const { toast } = await import('@/composables/toast')
    const store = useMemoryStore()
    mockedTriggerJob.mockRejectedValue(new ApiError('409004', '该线程已有进行中的记忆抽取任务'))

    const result = await store.triggerJob(THREAD)

    expect(result).toBeNull()
    expect(vi.mocked(toast)).toHaveBeenCalledWith('该会话已有进行中的整理任务')
    expect(mockedLoadJobs).not.toHaveBeenCalled()
  })

  it('triggerJob 403001 关闭态：固定词条警示「记忆功能已关闭」，返回 null 不上抛', async () => {
    const { toast } = await import('@/composables/toast')
    const store = useMemoryStore()
    mockedTriggerJob.mockRejectedValue(new ApiError('403001', '记忆功能已关闭'))

    const result = await store.triggerJob(THREAD)

    expect(result).toBeNull()
    expect(vi.mocked(toast)).toHaveBeenCalledWith('记忆功能已关闭')
  })

  it('triggerJob 其余错误（404001/网络）：ApiError 原样上抛（视图服务端 message 直达）', async () => {
    const store = useMemoryStore()
    mockedTriggerJob.mockRejectedValue(new ApiError('404001', '线程不存在'))
    await expect(store.triggerJob(THREAD)).rejects.toThrow('线程不存在')
  })
})
