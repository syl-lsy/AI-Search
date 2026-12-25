/**
 * test/component/turn-block-filegen-terminal.test.ts — TurnBlock × 文件生成区终态收口组件层
 * （评审 P2 #4 清偿：取消/失败轮零 spinner 残留 + 成功轮不受影响）。
 *
 * 与 unit/turn-store.test.ts 的分工：unit 断言 store 状态机投影（fileGenState 收口）；
 * 本文件以 store 真事件序列（stage(file_gen,running) → done(finish=…)）驱动投影后挂载
 * TurnBlock，断言渲染面——终态轮生成文件区整块消失（TurnBlock 侧 v-if=fileGenState!=='idle'
 * 门控，`frontend/src/components/answer/TurnBlock.vue:282`）、零 spinner 残留；成功对照组区照常。
 */
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { apiPost } from '@/api/client'
import TurnBlock from '@/components/answer/TurnBlock.vue'
import { i18n } from '@/i18n'
import { useTurnStore } from '@/stores/turn'
import type { ArtifactBrief, SseWireEvent } from '@/types/api'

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
vi.mock('@/composables/toast', () => ({ toast: vi.fn() }))

const mockedPost = vi.mocked(apiPost)

const THREAD_ID = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'
const TURN_ID = 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b'

/** wire 事件构造（同 unit/turn-store.test.ts 形态；§7.1 信封公共字段） */
function wire(id: number, event: SseWireEvent['event'], payload: Record<string, unknown>): SseWireEvent {
  return { id, event, data: { turn_id: TURN_ID, ...payload } } as SseWireEvent
}

/** ArtifactBrief 冻结五键合法条目（api.d.ts:682；artifact_id 为 v4 版本位合法值） */
const brief: ArtifactBrief = {
  artifact_id: 'b0af0003-0000-4000-8000-000000000003',
  artifact_type: 'file_gen',
  filename: '环境配置指南.pdf',
  content_type: 'application/pdf',
  size_bytes: 1200,
}

async function seededTurn() {
  mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
  const store = useTurnStore()
  await store.ask('测试问题', 'fast')
  return store
}

function mountTurn(turn: ReturnType<typeof useTurnStore>['turns'][string]) {
  return mount(TurnBlock, { props: { turn }, global: { plugins: [i18n] } })
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  sessionStorage.clear()
  vi.clearAllMocks()
})

describe('TurnBlock × 文件生成区终态收口（评审 P2 #4：取消/失败轮零 spinner 残留）', () => {
  it('取消轮：stage(file_gen,running)→done(finish=canceled) 后生成文件区整块消失（零 fgen-zone 零 spinner）', async () => {
    const store = await seededTurn()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'file_gen', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'done', {
      finish: 'canceled',
      degraded: false,
      degraded_reason: null,
      duration_ms: 100,
      source_count: 0,
      cancel_reason: 'user',
    }))
    const w = mountTurn(store.turns[TURN_ID]!)
    expect(w.find('[data-testid="fgen-zone"]').exists()).toBe(false)
    expect(w.find('[data-testid="fgen-running"]').exists()).toBe(false)
    expect(w.findAll('[data-testid="fgen-row"]')).toHaveLength(0)
  })

  it('轮级失败轮（finish=failed 契约值域外运行时防线；真失败轮经 reconcile 权威承载同口径）：零 spinner 残留', async () => {
    const store = await seededTurn()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'file_gen', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'done', { finish: 'failed', degraded: false, degraded_reason: null, duration_ms: 100, source_count: 0 }))
    const w = mountTurn(store.turns[TURN_ID]!)
    expect(w.find('[data-testid="fgen-zone"]').exists()).toBe(false)
    expect(w.find('[data-testid="fgen-running"]').exists()).toBe(false)
  })

  it('file_gen 段自身失败语义不变：stage(file_gen,failed)→done(finish=failed) 失败区照常渲染（零 spinner）', async () => {
    const store = await seededTurn()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'file_gen', status: 'failed', detail: '文件生成失败（脚本执行出错）' }))
    store.applyEvent(TURN_ID, wire(2, 'done', { finish: 'failed', degraded: false, degraded_reason: null, duration_ms: 100, source_count: 0 }))
    const w = mountTurn(store.turns[TURN_ID]!)
    expect(w.find('[data-testid="fgen-fail"]').exists()).toBe(true)
    expect(w.find('[data-testid="fgen-running"]').exists()).toBe(false)
  })

  it('成功轮不受影响：done(finish=completed) 带 artifacts → 生成文件区照常渲染（单文件卡 + 零 spinner）', async () => {
    const store = await seededTurn()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'file_gen', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 100, source_count: 0, artifacts: [brief] }))
    const w = mountTurn(store.turns[TURN_ID]!)
    expect(w.find('[data-testid="fgen-zone"]').exists()).toBe(true)
    expect(w.find('[data-testid="fgen-card"]').exists()).toBe(true)
    expect(w.find('[data-testid="fgen-running"]').exists()).toBe(false)
  })
})
