/**
 * test/unit/turn-memory-toast.test.ts — done 帧记忆 toast 消费（A55 GWT#1 前端判定点 +
 * REQ-031「已记住」；frontend-api.md §3 派发表 done 行 v1.51）。
 * done.memory_pii_rejected=true → toast「含敏感信息，未记住」（零原文回显——固定词条文案）
 * 且无「已记住」toast；done.memory_saved>0 → toast「已记住 · 本轮写入 {n} 条」；
 * 两键均缺省 → 无记忆 toast；互斥序 = pii_rejected 优先。
 */
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { apiPost } from '@/api/client'
import { toast } from '@/composables/toast'
import { usePrefsStore } from '@/stores/prefs'
import { useTurnStore } from '@/stores/turn'
import type { SseWireEvent } from '@/types/api'

const THREAD_ID = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'
const TURN_ID = 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b'

vi.mock('@/api/client', () => ({
  apiPost: vi.fn(),
  apiGet: vi.fn(),
  normalizeError: () => ({ name: 'ApiError', code: 'network_error', message: '网络异常，请稍后重试' }),
}))

vi.mock('@/sse/turnStream', () => ({
  subscribeTurn: vi.fn(() => ({ turnId: TURN_ID, state: 'connecting', closed: false, close: vi.fn() })),
  closeTurnStream: vi.fn(),
  peekTurnStream: vi.fn(),
}))

vi.mock('@/composables/toast', () => ({
  toast: vi.fn(),
}))

const mockedPost = vi.mocked(apiPost)
const mockedToast = vi.mocked(toast)

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  sessionStorage.clear()
  vi.clearAllMocks()
  mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
})

/** wire 事件构造（§7.1 信封公共字段补齐；单一 as 收窄沿 turn-store.test.ts 先例 §8.9①） */
function wire(id: number, payload: Record<string, unknown>): SseWireEvent {
  return {
    id,
    event: 'done',
    data: { seq: id, turn_id: TURN_ID, ts: '2026-11-01T08:12:00Z', ...payload },
  } as SseWireEvent
}

async function seedRunningTurn(): Promise<ReturnType<typeof useTurnStore>> {
  const store = useTurnStore()
  await store.ask('记住：我的手机号是 138xxxxxxxx，顺便查一下话费', 'fast')
  return store
}

describe('done 帧记忆 toast（A55 GWT#1 + REQ-031）', () => {
  it('memory_pii_rejected=true：toast「含敏感信息，未记住」，且无「已记住」toast（互补不同时出现）', async () => {
    const store = await seedRunningTurn()
    store.applyEvent(TURN_ID, wire(1, { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1000, source_count: 0, memory_pii_rejected: true }))
    expect(mockedToast).toHaveBeenCalledTimes(1)
    expect(mockedToast).toHaveBeenCalledWith('含敏感信息，未记住')
  })

  it('memory_saved=1：toast「已记住 · 本轮写入 1 条」', async () => {
    const store = await seedRunningTurn()
    store.applyEvent(TURN_ID, wire(1, { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1000, source_count: 0, memory_saved: 1 }))
    expect(mockedToast).toHaveBeenCalledTimes(1)
    expect(mockedToast).toHaveBeenCalledWith('已记住 · 本轮写入 1 条')
  })

  it('memory_saved=3：计数随 {n} 插值', async () => {
    const store = await seedRunningTurn()
    store.applyEvent(TURN_ID, wire(1, { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1000, source_count: 0, memory_saved: 3 }))
    expect(mockedToast).toHaveBeenCalledWith('已记住 · 本轮写入 3 条')
  })

  it('两键均缺省：无记忆 toast（无写入不出现——去重/超长/无痕/关闭态同口径）', async () => {
    const store = await seedRunningTurn()
    store.applyEvent(TURN_ID, wire(1, { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1000, source_count: 0 }))
    expect(mockedToast).not.toHaveBeenCalled()
  })

  it('memory_saved=0（防御形态）：不 toast（仅 >0 出现契约的运行时防线）', async () => {
    const store = await seedRunningTurn()
    store.applyEvent(TURN_ID, wire(1, { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1000, source_count: 0, memory_saved: 0 }))
    expect(mockedToast).not.toHaveBeenCalled()
  })

  it('无痕轮（prefs.incognito=true 发起）：done 两键恒缺省 → 零记忆 toast（REQ-036 判定点）', async () => {
    const prefs = usePrefsStore()
    prefs.toggleIncognito()
    const store = await seedRunningTurn()
    // 无痕轮服务端不发两键（后端门控）——前端消费面仅对缺省零 toast 的回归断言
    store.applyEvent(TURN_ID, wire(1, { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1000, source_count: 0 }))
    expect(mockedToast).not.toHaveBeenCalled()
    expect(store.turns[TURN_ID]?.memorySaved).toBeNull()
  })
})
