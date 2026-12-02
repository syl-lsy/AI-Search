/**
 * test/unit/turn-store-images.test.ts — turnStore 附图通道（M4 批次 3 REQ-025，规格 §5）。
 *
 * 断言面：ask/followUp 请求体 images 携带与缺省零键（G3）、reconcile 对账 attached_images
 * 回填（2.5 v1.49 可选键，无图轮键省略投影 null）、reselectWithScope 源轮带附图时
 * vision.reselectNoImages 提示且请求体零 images（规格 §2-M：重选轮零附图属产品降级）。
 * REST/SSE/toast 以 vi.mock 替身注入（沿 turn-store.test.ts 同构 scaffold）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { apiGet, apiPost } from '@/api/client'
import { toast } from '@/composables/toast'
import { i18n } from '@/i18n'
import { peekTurnStream, subscribeTurn } from '@/sse/turnStream'
import type { TurnStreamController } from '@/sse/turnStream'
import { useTurnStore } from '@/stores/turn'
import type { TurnDetail } from '@/types/api'

const THREAD_ID = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'
const TURN_ID = 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b'

vi.mock('@/api/client', () => ({
  apiPost: vi.fn(),
  apiGet: vi.fn(),
  normalizeError: () => ({ name: 'ApiError', code: 'network_error', message: '网络异常，请稍后重试' }),
}))

vi.mock('@/sse/turnStream', () => ({
  subscribeTurn: vi.fn(),
  closeTurnStream: vi.fn(),
  peekTurnStream: vi.fn(),
}))

vi.mock('@/composables/toast', () => ({
  toast: vi.fn(),
}))

const mockedPost = vi.mocked(apiPost)
const mockedGet = vi.mocked(apiGet)
const mockedSubscribe = vi.mocked(subscribeTurn)
const mockedPeek = vi.mocked(peekTurnStream)
const mockedToast = vi.mocked(toast)

function fakeController(): TurnStreamController {
  return { turnId: TURN_ID, state: 'connecting', closed: false, close: vi.fn() }
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  sessionStorage.clear()
  vi.clearAllMocks()
  mockedSubscribe.mockImplementation(() => fakeController())
  mockedPeek.mockReturnValue(undefined)
})

/** 构造 2.5 TurnDetail（本文件常量 id 填充；attached_images 按用例覆盖） */
function makeDetail(overrides: Partial<TurnDetail> = {}): TurnDetail {
  return {
    turn_id: TURN_ID,
    thread_id: THREAD_ID,
    mode: 'fast',
    status: 'completed',
    query: '测试问题',
    query_lang: 'zh',
    rewritten_queries: [],
    parent_turn_id: null,
    answer_md: '答案',
    sources: [],
    images: [],
    stages: [],
    degraded: false,
    degraded_reason: null,
    error: null,
    usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, cost_usd: 0 },
    duration_ms: 1200,
    export_available: false,
    created_at: '2026-12-01T08:12:00Z',
    finished_at: null,
    incognito: false,
    cancel_reason: null,
    followups: null,
    ...overrides,
  }
}

const ATTACHED: NonNullable<TurnDetail['attached_images']> = [
  {
    image_id: 'a1b2c3d4-0000-4000-8000-000000000001',
    url: `/api/v1/turns/${TURN_ID}/images/a1b2c3d4-0000-4000-8000-000000000001`,
    content_type: 'image/png',
    size_bytes: 12345,
  },
  {
    image_id: 'a1b2c3d4-0000-4000-8000-000000000002',
    url: `/api/v1/turns/${TURN_ID}/images/a1b2c3d4-0000-4000-8000-000000000002`,
    content_type: 'image/jpeg',
    size_bytes: 678,
  },
]

describe('ask/followUp：请求体 images 携带与缺省零键（G3）', () => {
  it('ask 带 images：POST body 携带 images 数组（data URL 形态原样透传）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    const images = ['data:image/png;base64,AAA', 'data:image/jpeg;base64,BBB']
    await store.ask('看图提问', 'fast', images)
    expect(mockedPost).toHaveBeenCalledWith('/api/v1/threads', {
      query: '看图提问',
      mode: 'fast',
      images,
    })
  })

  it('ask 不传 images：请求体无 images 键（无图轮请求逐字节现状——G3）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('纯文本提问', 'fast')
    const call = mockedPost.mock.calls.at(-1)!
    expect(call[0]).toBe('/api/v1/threads')
    expect(Object.hasOwn(call[1] as Record<string, unknown>, 'images')).toBe(false)
  })

  it('followUp 带 images：追问请求体携带 images', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    const images = ['data:image/webp;base64,CCC']
    await store.followUp(THREAD_ID, '追问', 'deep', undefined, images)
    expect(mockedPost).toHaveBeenCalledWith(`/api/v1/threads/${THREAD_ID}/turns`, {
      query: '追问',
      mode: 'deep',
      images,
    })
  })

  it('followUp override + images 同体：hitl 两键与 images 同请求齐（显式携带才出现）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    const images = ['data:image/png;base64,DDD']
    await store.followUp(THREAD_ID, '追问', 'fast', { scope: 'web_only', reselectOf: TURN_ID }, images)
    const body = mockedPost.mock.calls.at(-1)![1] as Record<string, unknown>
    expect(body).toMatchObject({
      query: '追问',
      mode: 'fast',
      images,
      hitl_scope_override: 'web_only',
      hitl_reselect_of: TURN_ID,
    })
  })
})

describe('reconcile：attached_images 对账回填（2.5 v1.49 可选键）', () => {
  it('detail 带 attached_images：turn.attachedImages 等值回填（数组序=position 升序投影）', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'completed', attached_images: ATTACHED }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.attachedImages).toEqual(ATTACHED)
    expect(turn.attachedImages).toHaveLength(2)
    expect(turn.attachedImages?.[0]?.image_id).toBe(ATTACHED[0]!.image_id)
  })

  it('detail 无 attached_images 键（无图轮）：turn.attachedImages=null（键省略投影 null）', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'completed' }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.attachedImages).toBeNull()
  })

  it('重复对账覆盖：先带图后无图 → attachedImages 收敛 null（REST 为准源）', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'completed', attached_images: ATTACHED }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'completed' }))
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.attachedImages).toBeNull()
  })
})

describe('reselectWithScope：源轮带附图的重选提示（规格 §2-M F7）', () => {
  it('源轮 attachedImages 非空：toast vision.reselectNoImages + 请求体带 override 零 images', async () => {
    // ask + reselectWithScope 共两次 POST——mockResolvedValue 常驻（末次调用=重选请求体）
    mockedPost.mockResolvedValue({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('带图轮', 'fast', ['data:image/png;base64,AAA'])
    store.turns[TURN_ID]!.attachedImages = ATTACHED
    mockedToast.mockClear()

    const data = await store.reselectWithScope(TURN_ID, 'web_only')

    expect(mockedToast).toHaveBeenCalledWith(i18n.global.t('vision.reselectNoImages'))
    expect(mockedToast).toHaveBeenCalledTimes(1)
    const body = mockedPost.mock.calls.at(-1)![1] as Record<string, unknown>
    expect(body.hitl_scope_override).toBe('web_only')
    expect(body.hitl_reselect_of).toBe(TURN_ID)
    expect(Object.hasOwn(body, 'images')).toBe(false)
    expect(data.turn_id).toBe(TURN_ID)
  })

  it('源轮无附图：零 toast（提示不误伤无图轮重选）+ 请求体照旧', async () => {
    mockedPost.mockResolvedValue({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('无图轮', 'fast')
    mockedToast.mockClear()

    await store.reselectWithScope(TURN_ID, 'kb_only')

    expect(mockedToast).not.toHaveBeenCalled()
    const body = mockedPost.mock.calls.at(-1)![1] as Record<string, unknown>
    expect(body.hitl_scope_override).toBe('kb_only')
    expect(Object.hasOwn(body, 'images')).toBe(false)
  })
})
