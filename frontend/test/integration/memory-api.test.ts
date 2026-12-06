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
  updateSettings,
} from '@/api/memory'
import { ApiError, client } from '@/api/client'
import { asEnvelope } from '@/mocks/envelope'
import type { MemoryItem, MemorySettings } from '@/types/api'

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
