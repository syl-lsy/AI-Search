/**
 * test/unit/turn-reselect.test.ts — HITL 手动重选 turnStore 动作单元测试
 * （frontend-api.md §4 turnStore 行 reselectWithScope(turnId, scope) v1.46；api.md §2.1/§2.4
 * CreateThreadRequest hitl_scope_override/hitl_reselect_of 两可选键 v1.46）。
 *
 * 覆盖：
 *   - reselectWithScope(turnId, scope)：以源轮上下文（threadId/question/mode）组装同线程追问
 *     POST §2.4，携带 hitl_scope_override=scope + hitl_reselect_of=turnId；新轮种子化 + SSE
 *     订阅 + 生成中集合（普通新轮渲染链路——override 轮无审批行无弹窗）
 *   - buildAskBody/followUp 可选参：显式携带 override 时两键随体；**缺省（G3 锁）追问体
 *     逐字节现状——两键绝不出现**（override 仅显式重选携带）
 *
 * REST/SSE/toast 以 vi.mock 替身注入——手法同 turn-approval.test.ts（unit 全 mock 零网络）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { apiPost } from '@/api/client'
import { subscribeTurn } from '@/sse/turnStream'
import { useTurnStore } from '@/stores/turn'

const THREAD_ID = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'
const SOURCE_TURN_ID = 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b'
const NEW_TURN_ID = 'd31b9d74-2a41-4f6e-b3c2-5d6e7f809a2c'

vi.mock('@/api/client', () => ({
  apiPost: vi.fn(),
  apiGet: vi.fn(),
  API_BASE_URL: '',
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
const mockedSubscribe = vi.mocked(subscribeTurn)

/** 种子源轮（approved 回看形态的上下文载体——reselectWithScope 只消费 question/threadId/mode） */
async function seedSourceTurn(question = 'KB 里怎么融合检索？', mode: 'fast' | 'deep' = 'fast') {
  mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: SOURCE_TURN_ID, status: 'running' })
  const store = useTurnStore()
  await store.ask(question, mode)
  return store
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('reselectWithScope（v1.46：同线程追问通道携带 override）', () => {
  it('以源轮 question/mode 发起同线程追问：POST §2.4 体含 query/mode/hitl_scope_override/hitl_reselect_of；新轮种子化 + 订阅 + 生成中集合', async () => {
    const store = await seedSourceTurn('KB 里怎么融合检索？', 'fast')
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: NEW_TURN_ID, status: 'running' })
    const data = await store.reselectWithScope(SOURCE_TURN_ID, 'kb_only')
    expect(data.turn_id).toBe(NEW_TURN_ID)
    expect(mockedPost).toHaveBeenCalledWith(`/api/v1/threads/${THREAD_ID}/turns`, {
      query: 'KB 里怎么融合检索？',
      mode: 'fast',
      hitl_scope_override: 'kb_only',
      hitl_reselect_of: SOURCE_TURN_ID,
    })
    // 普通新轮渲染链路：种子化 + SSE 订阅 + 生成中集合（override 轮零审批行零弹窗）
    const newTurn = store.turns[NEW_TURN_ID]!
    expect(newTurn).toBeDefined()
    expect(newTurn.question).toBe('KB 里怎么融合检索？')
    expect(newTurn.approval).toBeNull()
    expect(mockedSubscribe).toHaveBeenCalledWith(expect.objectContaining({ turnId: NEW_TURN_ID }))
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
  })

  it('mode 随源轮（deep 源轮重选仍走 deep）；scope 三值透传（web_only/both）', async () => {
    const store = await seedSourceTurn('深度研究：KB 检索策略', 'deep')
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: NEW_TURN_ID, status: 'queued' })
    await store.reselectWithScope(SOURCE_TURN_ID, 'web_only')
    expect(mockedPost).toHaveBeenLastCalledWith(`/api/v1/threads/${THREAD_ID}/turns`, {
      query: '深度研究：KB 检索策略',
      mode: 'deep',
      hitl_scope_override: 'web_only',
      hitl_reselect_of: SOURCE_TURN_ID,
    })
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: NEW_TURN_ID, status: 'running' })
    await store.reselectWithScope(SOURCE_TURN_ID, 'both')
    expect(mockedPost).toHaveBeenLastCalledWith(`/api/v1/threads/${THREAD_ID}/turns`, expect.objectContaining({ hitl_scope_override: 'both' }))
  })

  it('源轮不存在：拒绝且零 POST（防御路径——入口只挂已渲染轮，正常流不可达）', async () => {
    const store = useTurnStore()
    await expect(store.reselectWithScope('e31b9d74-2a41-4f6e-b3c2-5d6e7f809a9f', 'kb_only')).rejects.toThrow()
    expect(mockedPost).not.toHaveBeenCalled()
  })
})

describe('followUp/buildAskBody 可选 override 参（G3：缺省逐字节现状）', () => {
  it('缺省 override：追问体零 override 两键（不带 override 的追问行为逐字节现状）', async () => {
    const store = await seedSourceTurn()
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: NEW_TURN_ID, status: 'running' })
    await store.followUp(THREAD_ID, '追问问题', 'fast')
    expect(mockedPost).toHaveBeenCalledWith(`/api/v1/threads/${THREAD_ID}/turns`, { query: '追问问题', mode: 'fast' })
  })

  it('显式 override：followUp 可选参携带两键（仅显式重选携带——组件层经 reselectWithScope 传入）', async () => {
    const store = await seedSourceTurn()
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: NEW_TURN_ID, status: 'running' })
    await store.followUp(THREAD_ID, 'KB 里怎么融合检索？', 'fast', {
      scope: 'both',
      reselectOf: SOURCE_TURN_ID,
    })
    expect(mockedPost).toHaveBeenCalledWith(`/api/v1/threads/${THREAD_ID}/turns`, {
      query: 'KB 里怎么融合检索？',
      mode: 'fast',
      hitl_scope_override: 'both',
      hitl_reselect_of: SOURCE_TURN_ID,
    })
  })
})
