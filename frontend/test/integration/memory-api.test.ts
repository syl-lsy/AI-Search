/**
 * test/integration/memory-api.test.ts — src/api/memory.ts 对 client.ts 唯一出口接线
 * （memory-api.md §4.1/4.2/4.3/4.4/4.10；frontend-api.md §4 memoryStore 行「经 api/memory.ts
 * 唯一出口」v1.51）。adapter 截获请求断言 URL/method/payload + 信封 roundtrip
 * （沿 kb-api.test.ts 先例）。
 */
import { AxiosHeaders } from 'axios'
import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  fetchItems,
  fetchMemory,
  fetchProfile,
  fetchSettings,
  jobDetail,
  loadJobs,
  triggerJob,
  updateSettings,
} from '@/api/memory'
import { ApiError, client } from '@/api/client'
import { asEnvelope } from '@/mocks/envelope'
import type { ExtractionJob, MemoryItem, MemorySettings } from '@/types/api'

const captured: InternalAxiosRequestConfig[] = []

function okAdapter(data: unknown): AxiosAdapter {
  return vi.fn(async (config: InternalAxiosRequestConfig) => {
    captured.push(config)
    return { data, status: 200, statusText: 'OK', headers: new AxiosHeaders(), config }
  })
}

const originalAdapter = client.defaults.adapter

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
    memory_id: '0b1f3a2e-0000-4000-8000-000000000001',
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

beforeEach(() => {
  captured.length = 0
  client.defaults.adapter = okAdapter(asEnvelope(settings())) as typeof client.defaults.adapter
})

afterEach(() => {
  client.defaults.adapter = originalAdapter
  vi.restoreAllMocks()
})

describe('GET /api/v1/memory/settings（§4.1）', () => {
  it('路径与信封解包', async () => {
    client.defaults.adapter = okAdapter(asEnvelope(settings({ profile_enabled: true }))) as typeof client.defaults.adapter
    const data = await fetchSettings()
    expect(captured[0]?.method).toBe('get')
    expect(captured[0]?.url).toBe('/api/v1/memory/settings')
    expect(data.profile_enabled).toBe(true)
  })
})

describe('PUT /api/v1/memory/settings（§4.2：至少一字段）', () => {
  it('路径/方法/单字段体 + 响应回写', async () => {
    client.defaults.adapter = okAdapter(asEnvelope(settings({ memory_enabled: false }))) as typeof client.defaults.adapter
    const data = await updateSettings({ memory_enabled: false })
    expect(captured[0]?.method).toBe('put')
    expect(captured[0]?.url).toBe('/api/v1/memory/settings')
    // axios 默认 transformRequest 已序列化 body（adapter 截获到字符串）——反序列化后断言单字段体
    expect(JSON.parse(String(captured[0]?.data))).toEqual({ memory_enabled: false })
    expect(data.memory_enabled).toBe(false)
  })
})

describe('GET /api/v1/memory/items（§4.3：分页+过滤参数透传）', () => {
  it('缺省 limit/offset', async () => {
    client.defaults.adapter = okAdapter(asEnvelope({ total: 1, items: [item()] })) as typeof client.defaults.adapter
    const data = await fetchItems()
    expect(captured[0]?.url).toBe('/api/v1/memory/items')
    expect(captured[0]?.params).toEqual({ limit: 50, offset: 0 })
    expect(data.total).toBe(1)
    expect(data.items[0]?.importance).toBe(1.0)
    expect(data.items[0]?.score_eff).toBeNull()
  })

  it('q/category/validity 查询参数原样透传（P1 检索筛选的 store 查询形态）', async () => {
    client.defaults.adapter = okAdapter(asEnvelope({ total: 0, items: [] })) as typeof client.defaults.adapter
    await fetchItems({ q: '技术栈', category: 'fact', validity: 'all' })
    expect(captured[0]?.params).toEqual({ limit: 50, offset: 0, q: '技术栈', category: 'fact', validity: 'all' })
  })
})

describe('GET /api/v1/memory/items/{memory_id}（§4.4）', () => {
  it('路径参数拼接 + 404001 错误信封抛 ApiError', async () => {
    client.defaults.adapter = okAdapter(asEnvelope(item())) as typeof client.defaults.adapter
    const data = await fetchMemory('0b1f3a2e-0000-4000-8000-000000000001')
    expect(captured[0]?.url).toBe('/api/v1/memory/items/0b1f3a2e-0000-4000-8000-000000000001')
    expect(data.memory_id).toBe('0b1f3a2e-0000-4000-8000-000000000001')

    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => ({
      data: { code: '404001', message: '该记忆不存在' },
      status: 404,
      statusText: 'Not Found',
      headers: new AxiosHeaders(),
      config,
    })) as unknown as typeof client.defaults.adapter
    await expect(fetchMemory('0b1f3a2e-0000-4000-8000-0000000000ff')).rejects.toMatchObject({
      code: '404001',
      message: '该记忆不存在',
    } satisfies Partial<ApiError>)
  })
})

describe('GET /api/v1/memory/profile（§4.10：空文档占位）', () => {
  it('markdown=""/updated_at=null 空态透传', async () => {
    client.defaults.adapter = okAdapter(asEnvelope({ markdown: '', updated_at: null })) as typeof client.defaults.adapter
    const data = await fetchProfile()
    expect(captured[0]?.url).toBe('/api/v1/memory/profile')
    expect(data).toEqual({ markdown: '', updated_at: null })
  })
})

/* ---------------- §4.12~4.14 抽取任务族（M6 批次 6，api.md 总表 #31~33） ---------------- */

const JOB_ID = '5e2d9a6b-0000-4000-8000-000000000001'
const JOB_THREAD = '7d2f0a1e-0000-4000-8000-000000000001'

function jobFixture(): ExtractionJob {
  return {
    job_id: JOB_ID,
    thread_id: JOB_THREAD,
    trigger_type: 'thread_idle',
    status: 'completed',
    input_turn_count: 6,
    applied_count: 3,
    fail_reason: null,
    usage: { total_tokens: 18400, cost_usd: null },
    started_at: '2026-11-01T09:05:00Z',
    finished_at: '2026-11-01T09:05:24Z',
    created_at: '2026-11-01T09:05:00Z',
  }
}

describe('GET /api/v1/memory/extraction/jobs（§4.12 列表）', () => {
  it('缺省 limit/offset + status/thread_id 过滤透传 + {total, items} 信封解包', async () => {
    client.defaults.adapter = okAdapter(asEnvelope({ total: 1, items: [jobFixture()] })) as typeof client.defaults.adapter
    const data = await loadJobs()
    expect(captured[0]?.url).toBe('/api/v1/memory/extraction/jobs')
    expect(captured[0]?.params).toEqual({ limit: 50, offset: 0 })
    expect(data.total).toBe(1)
    expect(data.items[0]?.status).toBe('completed')
    expect(data.items[0]?.input_turn_count).toBe(6)

    await loadJobs({ status: 'failed', thread_id: JOB_THREAD })
    expect(captured[1]?.params).toEqual({ limit: 50, offset: 0, status: 'failed', thread_id: JOB_THREAD })
  })
})

describe('GET /api/v1/memory/extraction/jobs/{job_id}（§4.13 详情）', () => {
  it('路径段拼接 + applied/input_turn_ids 详情面 + 404001 错误信封抛 ApiError', async () => {
    client.defaults.adapter = okAdapter(
      asEnvelope({ ...jobFixture(), applied: [{ op: 'add', key: 'style:lang', reason: '显式指令' }], input_turn_ids: ['c31b9d74-0000-4000-8000-000000000001'] }),
    ) as typeof client.defaults.adapter
    const data = await jobDetail(JOB_ID)
    expect(captured[0]?.url).toBe(`/api/v1/memory/extraction/jobs/${JOB_ID}`)
    expect(data.applied).toHaveLength(1)
    expect(data.applied?.[0]?.op).toBe('add')
    expect(data.input_turn_ids).toHaveLength(1)

    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => ({
      data: { code: '404001', message: '抽取任务不存在' },
      status: 404,
      statusText: 'Not Found',
      headers: new AxiosHeaders(),
      config,
    })) as unknown as typeof client.defaults.adapter
    await expect(jobDetail('5e2d9a6b-0000-4000-8000-0000000000ff')).rejects.toMatchObject({
      code: '404001',
      message: '抽取任务不存在',
    } satisfies Partial<ApiError>)
  })
})

describe('POST /api/v1/memory/extraction/jobs（§4.14 手动触发/补偿）', () => {
  it('请求体 {thread_id} + 201 data {job_id, status:"pending"} + 409004 错误信封抛 ApiError', async () => {
    client.defaults.adapter = okAdapter(asEnvelope({ job_id: JOB_ID, status: 'pending' })) as typeof client.defaults.adapter
    const data = await triggerJob(JOB_THREAD)
    expect(captured[0]?.method).toBe('post')
    expect(captured[0]?.url).toBe('/api/v1/memory/extraction/jobs')
    expect(JSON.parse(String(captured[0]?.data))).toEqual({ thread_id: JOB_THREAD })
    expect(data.status).toBe('pending')

    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => ({
      data: { code: '409004', message: '该线程已有进行中的记忆抽取任务' },
      status: 409,
      statusText: 'Conflict',
      headers: new AxiosHeaders(),
      config,
    })) as unknown as typeof client.defaults.adapter
    await expect(triggerJob(JOB_THREAD)).rejects.toMatchObject({
      code: '409004',
      message: '该线程已有进行中的记忆抽取任务',
    } satisfies Partial<ApiError>)
  })
})
