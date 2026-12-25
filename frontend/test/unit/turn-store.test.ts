/**
 * test/unit/turn-store.test.ts — turnStore 单元测试（§3 派发表逐行 + §4 store 划分）。
 *
 * REST（@/api/client）与 SSE 传输层（@/sse/turnStream）以 vi.mock 替身注入——
 * 本文件只断言 store 状态机投影与编排行为；§7.4 序列联装见 integration/sse-pipeline.test.ts。
 */
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { apiGet, apiPost } from '@/api/client'
import { toast } from '@/composables/toast'
import { THREAD_ID_FAST, TURN_ID_FAST } from '@/mocks/turnDetails'
import { closeTurnStream, peekTurnStream, subscribeTurn } from '@/sse/turnStream'
import type { SubscribeTurnOptions, TurnStreamController, TurnStreamState } from '@/sse/turnStream'
import { usePrefsStore } from '@/stores/prefs'
import { useTurnStore } from '@/stores/turn'
import type { ArtifactBrief, SseWireEvent, TurnDetail } from '@/types/api'

const THREAD_ID = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'
const TURN_ID = 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b'
const OTHER_TURN_ID = '9f8e7d6c-5b4a-4321-8fed-cba987654321'

/** normalizeError 归一结果可调（regenerate 409006 用例断言服务端 message 直达 toast；缺省=网络兜底文案） */
const normalizeState = vi.hoisted(() => ({ message: '网络异常，请稍后重试' }))

vi.mock('@/api/client', () => ({
  apiPost: vi.fn(),
  apiGet: vi.fn(),
  // store 失败兜底链消费（normalizeError 归一 toast 文案）——mock 面须与 store import 面同构
  normalizeError: () => ({
    name: 'ApiError',
    code: 'network_error',
    message: normalizeState.message,
  }),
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
const mockedClose = vi.mocked(closeTurnStream)
const mockedPeek = vi.mocked(peekTurnStream)
const mockedToast = vi.mocked(toast)

/** 被订阅捕获的传输层回调（onEvent/onStateChange/onClosed） */
function capturedCallbacks(): SubscribeTurnOptions['callbacks'] {
  const call = mockedSubscribe.mock.calls.at(-1)
  if (!call) throw new Error('subscribeTurn 未被调用')
  return call[0]!.callbacks
}

function fakeController(): TurnStreamController {
  return { turnId: TURN_ID, state: 'connecting', closed: false, close: vi.fn() }
}

/** 构造 2.5 TurnDetail（以本文件常量 id 填充） */
function makeDetail(overrides: Partial<TurnDetail> = {}): TurnDetail {
  return {
    turn_id: TURN_ID,
    thread_id: THREAD_ID,
    mode: 'fast',
    status: 'running',
    query: '测试问题',
    query_lang: 'zh',
    rewritten_queries: [],
    parent_turn_id: null,
    answer_md: '',
    sources: [],
    images: [],
    stages: [],
    degraded: false,
    degraded_reason: null,
    error: null,
    usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, cost_usd: 0 },
    duration_ms: 0,
    export_available: false,
    created_at: '2026-11-01T08:12:00Z',
    finished_at: null,
    incognito: false,
    cancel_reason: null,
    followups: null,
    ...overrides,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  sessionStorage.clear()
  vi.clearAllMocks()
  normalizeState.message = '网络异常，请稍后重试'
  mockedSubscribe.mockImplementation(() => fakeController())
  mockedPeek.mockReturnValue(undefined)
})

/** wire 事件构造（id=seq，data 补 §7.1 信封公共字段；测试 fixture 构造用单一 as 收窄，§8.9①） */
function wire(
  id: number,
  event: SseWireEvent['event'],
  payload: Record<string, unknown>,
  turnId: string = TURN_ID,
): SseWireEvent {
  return {
    id,
    event,
    data: { seq: id, turn_id: turnId, ts: '2026-11-01T08:12:00Z', ...payload },
  } as SseWireEvent
}

describe('ask()（生命周期 1：POST 建轮 + GET 订阅两段式；§2 注入约定）', () => {
  it('prefs 全缺省：提交体仅 {query, mode}（model/incognito/on_conflict 均不携带）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    expect(mockedPost).toHaveBeenCalledWith('/api/v1/threads', { query: '测试问题', mode: 'fast' })
  })

  it('prefs 有值：提交体注入 model/incognito/on_conflict（从 prefsStore 统一注入，禁止组件散拼）', async () => {
    const prefs = usePrefsStore()
    prefs.setModel('glm')
    prefs.toggleIncognito()
    prefs.setOnConflict('enqueue')
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'deep')
    expect(mockedPost).toHaveBeenCalledWith('/api/v1/threads', {
      query: '测试问题',
      mode: 'deep',
      model: 'glm',
      incognito: true,
      on_conflict: 'enqueue',
    })
  })

  it('建轮成功即种子化 turn + 生成中集合加入 + 订阅（fast 轮 holdAfterDone=true）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    const data = await store.ask('测试问题', 'fast')
    expect(data.turn_id).toBe(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.question).toBe('测试问题')
    expect(turn.status).toBe('running')
    expect(turn.mode).toBe('fast')
    expect(turn.lastSeq).toBe(0)
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
    expect(store.liveTurnId).toBe(TURN_ID)
    expect(mockedSubscribe).toHaveBeenCalledTimes(1)
    expect(mockedSubscribe.mock.calls[0]![0].holdAfterDone).toBe(true)
  })

  it('deep 轮 holdAfterDone=false（生命周期 13 仅 fast 轮保活）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('深度问题', 'deep')
    expect(mockedSubscribe.mock.calls[0]![0].holdAfterDone).toBe(false)
  })

  it('种子缺省 exportAvailable=false（ask 新轮不渲染服务端导出报告项——api.md §2.5 判据须待 2.5 对账回写）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'deep')
    expect(store.turns[TURN_ID]!.exportAvailable).toBe(false)
  })

  it('POST 失败：抛出错误、不种子化、不进生成中集合、不订阅', async () => {
    mockedPost.mockRejectedValueOnce(new Error('409001'))
    const store = useTurnStore()
    await expect(store.ask('重复问题', 'fast')).rejects.toThrow('409001')
    expect(store.turns[TURN_ID]).toBeUndefined()
    expect(store.generatingThreadIds.size).toBe(0)
    expect(mockedSubscribe).not.toHaveBeenCalled()
  })
})

describe('followUp()（§1 AnswerView 追问：POST /threads/{id}/turns，注入口径同 ask）', () => {
  it('提交体带 mode + prefs 注入；种子化并订阅', async () => {
    const prefs = usePrefsStore()
    prefs.setOnConflict('interrupt')
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'queued' })
    const store = useTurnStore()
    await store.followUp(THREAD_ID, '追问问题', 'fast')
    expect(mockedPost).toHaveBeenCalledWith(`/api/v1/threads/${THREAD_ID}/turns`, {
      query: '追问问题',
      mode: 'fast',
      on_conflict: 'interrupt',
    })
    expect(store.turns[TURN_ID]!.status).toBe('queued')
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
  })
})

describe('applyEvent 派发表（§3 事件 → store 单一状态机）', () => {
  async function seeded(mode: 'fast' | 'deep' = 'fast') {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', mode)
    return store
  }

  it('stage：按 stage_key 就地状态机 pending→running→done；progress/detail/extra 就位；重复 key 不插新节点', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'rewrite', status: 'running', label: '改写意图' }))
    store.applyEvent(TURN_ID, wire(2, 'stage', { stage_key: 'rewrite', status: 'done' }))
    store.applyEvent(TURN_ID, wire(3, 'stage', { stage_key: 'search', status: 'running', label: '并行搜索', progress: { current: 1, total: 3 }, detail: 'SearXNG 0/3', extra: { subtopics: 3 } }))
    const stages = store.turns[TURN_ID]!.stages
    expect(stages).toHaveLength(2)
    expect(stages[0]).toMatchObject({ stage_key: 'rewrite', status: 'done' })
    expect(stages[1]).toMatchObject({
      stage_key: 'search',
      status: 'running',
      label: '并行搜索',
      progress: { current: 1, total: 3 },
      detail: 'SearXNG 0/3',
      extra: { subtopics: 3 },
    })
    expect(store.turns[TURN_ID]!.lastSeq).toBe(3)
  })

  it('token/thinking 双缓冲（v1.4→v1.49 段归属）：thinking 独立缓冲绝不入 answer_md；缺键回退 write#0', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'token', { delta: '答案A' }))
    store.applyEvent(TURN_ID, wire(2, 'thinking', { delta: '思考B' }))
    store.applyEvent(TURN_ID, wire(3, 'token', { delta: '答案C' }))
    store.applyEvent(TURN_ID, wire(4, 'thinking', { delta: '思考D' }))
    const turn = store.turns[TURN_ID]!
    expect(turn.answer_md).toBe('答案A答案C')
    // v1.52 delta 可选键 stage_key 缺省（旧事件兼容形态）→ 回退当前 running 段；无 running 段时兜底 write#0
    expect(turn.thinkingByStage['write#0']).toBe('思考B思考D')
    expect('thinking_md' in turn).toBe(false) // 整轮单一 thinking_md 字段已随段归属移除
  })

  it('sources：批次追加按 ref_no 排序；同 ref_no 更新不重复插', async () => {
    const store = await seeded()
    const s1 = { source_id: 'a', ref_no: 2, source_type: 'web', title: '第二', url: 'https://b.example', snippet: '', score: 0.8, snapshot_available: false, kb_doc_id: null }
    const s2 = { source_id: 'b', ref_no: 1, source_type: 'web', title: '第一', url: 'https://a.example', snippet: '', score: 0.9, snapshot_available: false, kb_doc_id: null }
    store.applyEvent(TURN_ID, wire(1, 'sources', { batch: [s1], total: 2 }))
    store.applyEvent(TURN_ID, wire(2, 'sources', { batch: [s2], total: 2 }))
    expect(store.turns[TURN_ID]!.sources.map((s) => s.ref_no)).toEqual([1, 2])
    // 同 ref_no 更新（snapshot_available false→true）不重复插
    store.applyEvent(TURN_ID, wire(3, 'sources', { batch: [{ ...s2, snapshot_available: true }], total: 2 }))
    const sources = store.turns[TURN_ID]!.sources
    expect(sources).toHaveLength(2)
    expect(sources.find((s) => s.ref_no === 1)!.snapshot_available).toBe(true)
  })

  it('images：一次性写入（至多一次事件）；v1.12 键可省条目原样保留（仅 url 不伪造缺键）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(5, 'images', { images: [{ url: 'https://example.com/a.png' }] }))
    expect(store.turns[TURN_ID]!.images).toEqual([{ url: 'https://example.com/a.png' }])
    expect(Object.hasOwn(store.turns[TURN_ID]!.images[0]!, 'title')).toBe(false)
  })

  it('context_compact（仅 deep）：记录 compactSeq（重放边界）与 compactAt', async () => {
    const store = await seeded('deep')
    store.applyEvent(TURN_ID, wire(12, 'context_compact', { summarized_messages: 12, released_tokens: 58000, retained_tokens: 9000, offloaded_files: [] }))
    expect(store.turns[TURN_ID]!.compactSeq).toBe(12)
    expect(store.turns[TURN_ID]!.compactAt).toBe('2026-11-01T08:12:00Z')
  })

  it('memory：memory_hits 写入（M6 数据形态）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'memory', { items: [{ memory_id: 'm1', text_head: '回答使用中文', category: 'style', channel: 'prompt', score: 0.6 }], profile_used: true, truncated: false }))
    expect(store.turns[TURN_ID]!.memory_hits).toEqual({ profile_used: true, items: [{ memory_id: 'm1', text_head: '回答使用中文', category: 'style', channel: 'prompt', score: 0.6 }] })
  })

  it('done：终态置位 + cancelReason 写入 + 生成中集合移除（生命周期 12）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(9, 'done', { finish: 'canceled', degraded: false, degraded_reason: null, duration_ms: 100, source_count: 0, cancel_reason: 'superseded' }))
    const turn = store.turns[TURN_ID]!
    expect(turn.status).toBe('canceled')
    expect(turn.cancelReason).toBe('superseded')
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
  })

  it('done(completed) 无 cancel_reason：cancelReason=null；finish=degraded 记录 degradedReason', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(9, 'done', { finish: 'degraded', degraded: true, degraded_reason: 'timeout', duration_ms: 100, source_count: 0 }))
    const turn = store.turns[TURN_ID]!
    expect(turn.status).toBe('degraded')
    expect(turn.cancelReason).toBeNull()
    expect(turn.degradedReason).toBe('timeout')
  })

  it('followups（v1.9）：写入该轮 followups；重放同 seq 幂等不重复写入', async () => {
    const store = await seeded()
    const ev = wire(10, 'followups', { items: ['追问一', '追问二'] })
    store.applyEvent(TURN_ID, ev)
    expect(store.turns[TURN_ID]!.followups).toEqual(['追问一', '追问二'])
    store.applyEvent(TURN_ID, ev) // seq ≤ lastSeq → 控制事件幂等门丢弃
    expect(store.turns[TURN_ID]!.followups).toEqual(['追问一', '追问二'])
    expect(store.turns[TURN_ID]!.lastSeq).toBe(10)
  })

  it('followups 非法载荷静默丢弃（安全审计 P3-3：items 混入非字符串/非数组不入 state，与后端静默语义一致）', async () => {
    const store = await seeded()
    // 混入非字符串元素（契约回归形态）→ 整批丢弃、维持既有值（null）
    store.applyEvent(TURN_ID, wire(11, 'followups', { items: ['ok', 42, null] }))
    expect(store.turns[TURN_ID]!.followups).toBeNull()
    // items 非数组 → 同口径丢弃
    store.applyEvent(TURN_ID, wire(12, 'followups', { items: 'not-an-array' }))
    expect(store.turns[TURN_ID]!.followups).toBeNull()
    // 非法载荷仍推进 lastSeq（游标与内容分离——丢弃不卡重放门）
    expect(store.turns[TURN_ID]!.lastSeq).toBe(12)
    // 守卫不误伤：合法形态照常写入
    store.applyEvent(TURN_ID, wire(13, 'followups', { items: ['合法追问'] }))
    expect(store.turns[TURN_ID]!.followups).toEqual(['合法追问'])
  })

  it('error（非终态）：errorMsg + 对应节点标 failed；status 与生成中集合不动', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'search', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'error', { code: '500201', message: '全部搜索源不可用', stage_key: 'search' }))
    const turn = store.turns[TURN_ID]!
    expect(turn.errorMsg).toBe('全部搜索源不可用')
    expect(turn.status).toBe('running')
    expect(turn.stages.find((s) => s.stage_key === 'search')!.status).toBe('failed')
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
  })

  it('控制事件 seq ≤ lastSeq 幂等丢弃（重放去重）；token/thinking 豁免（合帧 maxSeq==lastSeq）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(5, 'token', { delta: 'A' }))
    expect(store.turns[TURN_ID]!.lastSeq).toBe(5)
    store.applyEvent(TURN_ID, wire(5, 'sources', { batch: [], total: 0 })) // 控制事件同 seq → 丢
    expect(store.turns[TURN_ID]!.sources).toHaveLength(0)
    store.applyEvent(TURN_ID, wire(5, 'token', { delta: 'B' })) // 合帧 flush maxSeq==lastSeq → 豁免
    expect(store.turns[TURN_ID]!.answer_md).toBe('AB')
  })

  it('未知轮 / turn_id 不匹配：防御性忽略', async () => {
    const store = await seeded()
    expect(() => store.applyEvent('00000000-0000-4000-8000-000000000000', wire(1, 'token', { delta: 'x' }))).not.toThrow()
    store.applyEvent(TURN_ID, wire(1, 'token', { delta: 'x' }, OTHER_TURN_ID))
    expect(store.turns[TURN_ID]!.answer_md).toBe('')
  })

  it('lastSeq 推进时持久化 sessionStorage ai-search.seq.{turnId}（OQ-35 v1.30：单键 JSON 双值 {lastSeq,compactSeq}）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(3, 'token', { delta: 'x' }))
    expect(JSON.parse(sessionStorage.getItem(`ai-search.seq.${TURN_ID}`)!)).toEqual({ lastSeq: 3, compactSeq: 0 })
  })
})

describe('B23 阶段思考链归属（v1.49/v1.52/v1.54：thinkingByStage 按 (stage_key, 段序) 归属）', () => {
  async function seededDeep() {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('深度问题', 'deep')
    return store
  }

  it('delta 帧按 stage_key 归属当前段：write 流式增量落 write#0、不入 answer_md；段序随 running 推进', async () => {
    const store = await seededDeep()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'write', status: 'running', label: '综合中' }))
    store.applyEvent(TURN_ID, wire(2, 'thinking', { delta: '先比较事件模型', stage_key: 'write' }))
    store.applyEvent(TURN_ID, wire(3, 'thinking', { delta: '，再定位扇出语义…', stage_key: 'write' }))
    const turn = store.turns[TURN_ID]!
    expect(turn.thinkingByStage['write#0']).toBe('先比较事件模型，再定位扇出语义…')
    expect(turn.answer_md).toBe('')
    // write 行 segId 指向当前段（Timeline 折叠区数据锚点）
    expect(turn.stages.find((s) => s.stage_key === 'write')!.segId).toBe('write#0')
  })

  it('缺键回退=当前 running 阶段段（v1.52 旧事件兼容）：rewrite running 期缺键 delta 归 rewrite#0', async () => {
    const store = await seededDeep()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'rewrite', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'thinking', { delta: '旧事件无段键' }))
    expect(store.turns[TURN_ID]!.thinkingByStage['rewrite#0']).toBe('旧事件无段键')
  })

  it('聚合帧以 content 整体替换该段缓冲：「先 delta 后聚合帧」与「直接聚合帧」终态一致（重放幂等）', async () => {
    const store = await seededDeep()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'write', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'thinking', { delta: '增量甲', stage_key: 'write' }))
    store.applyEvent(TURN_ID, wire(3, 'thinking', { delta: '增量乙', stage_key: 'write' }))
    store.applyEvent(TURN_ID, wire(4, 'thinking', { stage_key: 'write', content: '聚合帧权威全文' }))
    expect(store.turns[TURN_ID]!.thinkingByStage['write#0']).toBe('聚合帧权威全文')

    // 另一轮直聚形态（缓冲重放另一序）：终态一致
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: OTHER_TURN_ID, status: 'running' })
    await store.followUp(THREAD_ID, '另一轮', 'deep')
    store.applyEvent(OTHER_TURN_ID, wire(1, 'stage', { stage_key: 'write', status: 'running' }, OTHER_TURN_ID))
    store.applyEvent(OTHER_TURN_ID, wire(2, 'thinking', { stage_key: 'write', content: '聚合帧权威全文' }, OTHER_TURN_ID))
    expect(store.turns[OTHER_TURN_ID]!.thinkingByStage['write#0']).toBe('聚合帧权威全文')
  })

  it('聚合帧按 seq 门幂等：重放同 seq 不重复进入（控制事件口径）', async () => {
    const store = await seededDeep()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'write', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'thinking', { delta: '增量', stage_key: 'write' }))
    store.applyEvent(TURN_ID, wire(3, 'thinking', { stage_key: 'write', content: '权威全文' }))
    const seq3 = wire(3, 'thinking', { stage_key: 'write', content: '权威全文' })
    store.applyEvent(TURN_ID, seq3) // 重放：seq ≤ lastSeq → 控制事件幂等门丢弃
    expect(store.turns[TURN_ID]!.thinkingByStage['write#0']).toBe('权威全文')
    expect(store.turns[TURN_ID]!.lastSeq).toBe(3)
  })

  it('reflect 回路两轮：running→done→running 推进段序，各段各自缓冲（v1.54 回路节点多段）', async () => {
    const store = await seededDeep()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'reflect', status: 'running', label: '反思第 1/2 轮' }))
    store.applyEvent(TURN_ID, wire(2, 'thinking', { delta: '第 1 轮反思全文', stage_key: 'reflect' }))
    store.applyEvent(TURN_ID, wire(3, 'stage', { stage_key: 'reflect', status: 'done' }))
    store.applyEvent(TURN_ID, wire(4, 'stage', { stage_key: 'search', status: 'running' }))
    store.applyEvent(TURN_ID, wire(5, 'stage', { stage_key: 'search', status: 'done' }))
    store.applyEvent(TURN_ID, wire(6, 'stage', { stage_key: 'reflect', status: 'running', label: '反思第 2/2 轮' }))
    store.applyEvent(TURN_ID, wire(7, 'thinking', { delta: '第 2 轮反思全文', stage_key: 'reflect' }))
    const turn = store.turns[TURN_ID]!
    expect(turn.thinkingByStage['reflect#0']).toBe('第 1 轮反思全文')
    expect(turn.thinkingByStage['reflect#1']).toBe('第 2 轮反思全文')
    // F1 修复（frontend-api §3「原时间线+追加段」同构）：段序推进=追加新行不覆写——
    // reflect#0 行保留（第 1 轮思考链承载不被夺走）、reflect#1 行追加（最新段）
    const reflectRows = turn.stages.filter((s) => s.stage_key === 'reflect')
    expect(reflectRows).toHaveLength(2)
    expect(reflectRows[0]).toMatchObject({ segId: 'reflect#0', status: 'done' })
    expect(reflectRows[1]).toMatchObject({ segId: 'reflect#1', status: 'running' })
  })

  it('plan 一次性全文 delta（v1.54 OQ-49 扩面形态）：整块落 plan#0，段非空才具渲染资格', async () => {
    const store = await seededDeep()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'plan', status: 'running', label: '规划 4 个子课题' }))
    store.applyEvent(TURN_ID, wire(2, 'thinking', { delta: '先拆解为四个子课题…', stage_key: 'plan' }))
    store.applyEvent(TURN_ID, wire(3, 'stage', { stage_key: 'plan', status: 'done' }))
    expect(store.turns[TURN_ID]!.thinkingByStage['plan#0']).toBe('先拆解为四个子课题…')
  })

  it('regenerate 清空重渲边界：stage(write,running) 清当前 write 段缓冲、旧段保留（生命周期 14 v1.49 扩）', async () => {
    const store = await seededDeep()
    // 首轮：write#0 已有思考链与答案（终态形态）
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'write', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'thinking', { delta: '首轮思考', stage_key: 'write' }))
    store.applyEvent(TURN_ID, wire(3, 'token', { delta: '首轮答案' }))
    store.applyEvent(TURN_ID, wire(4, 'stage', { stage_key: 'write', status: 'done' }))
    store.applyEvent(TURN_ID, wire(5, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1, source_count: 0 }))
    // regenerate 重放形态：二次 stage(write,running) 触发清空重渲边界
    store.applyEvent(TURN_ID, wire(6, 'stage', { stage_key: 'write', status: 'running', label: '综合中' }))
    const turn = store.turns[TURN_ID]!
    expect(turn.answer_md).toBe('')
    expect(turn.thinkingByStage['write#0']).toBe('首轮思考') // 旧段保留（§2.5 原时间线 + 追加段口径）
    expect(turn.thinkingByStage['write#1']).toBeUndefined() // 新段清位
    // F1 修复：段序推进追加新行——write#0 行保留（旧段思考链承载）、write#1 行追加
    const writeRows = turn.stages.filter((s) => s.stage_key === 'write')
    expect(writeRows).toHaveLength(2)
    expect(writeRows[0]).toMatchObject({ segId: 'write#0', status: 'done' })
    expect(writeRows[1]).toMatchObject({ segId: 'write#1', status: 'running', label: '综合中' })
  })

  it('F1 回归锁：regenerate 追加行后 done 帧落该 key 最新段（write#1 置 done），write#0 行不被触碰', async () => {
    const store = await seededDeep()
    // 首轮：write#0 完成
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'write', status: 'running', label: '综合中' }))
    store.applyEvent(TURN_ID, wire(2, 'thinking', { delta: '首轮思考', stage_key: 'write' }))
    store.applyEvent(TURN_ID, wire(3, 'stage', { stage_key: 'write', status: 'done' }))
    store.applyEvent(TURN_ID, wire(4, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1, source_count: 0 }))
    expect(store.turns[TURN_ID]!.stages.filter((s) => s.stage_key === 'write')).toHaveLength(1)
    // regenerate：二次 stage(write,running) 段序推进 → 追加 write#1 行（旧行原样保留）
    store.applyEvent(TURN_ID, wire(5, 'stage', { stage_key: 'write', status: 'running', label: '重新综合' }))
    let writeRows = store.turns[TURN_ID]!.stages.filter((s) => s.stage_key === 'write')
    expect(writeRows).toHaveLength(2)
    expect(writeRows[0]).toMatchObject({ segId: 'write#0', status: 'done', label: '综合中' })
    expect(writeRows[1]).toMatchObject({ segId: 'write#1', status: 'running', label: '重新综合' })
    // 新段思考链落新段、旧段不受扰
    store.applyEvent(TURN_ID, wire(6, 'thinking', { delta: '新段思考', stage_key: 'write' }))
    expect(store.turns[TURN_ID]!.thinkingByStage['write#0']).toBe('首轮思考')
    expect(store.turns[TURN_ID]!.thinkingByStage['write#1']).toBe('新段思考')
    // done 帧落最新段（write#1 置 done），write#0 行不被触碰
    store.applyEvent(TURN_ID, wire(7, 'stage', { stage_key: 'write', status: 'done' }))
    writeRows = store.turns[TURN_ID]!.stages.filter((s) => s.stage_key === 'write')
    expect(writeRows).toHaveLength(2)
    expect(writeRows[0]).toMatchObject({ segId: 'write#0', status: 'done' })
    expect(writeRows[1]).toMatchObject({ segId: 'write#1', status: 'done' })
  })

  it('stage 行 segId 常驻：upsertStage 新节点 / markStageFailed 补节点均携带段标识', async () => {
    const store = await seededDeep()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'search', status: 'running' }))
    expect(store.turns[TURN_ID]!.stages[0]!.segId).toBe('search#0')
    // error 定位未 running 过的节点（防御形态）→ 补节点带 currentSegId
    store.applyEvent(TURN_ID, wire(2, 'error', { code: '500201', message: 'x', stage_key: 'read' }))
    expect(store.turns[TURN_ID]!.stages.find((s) => s.stage_key === 'read')!.segId).toBe('read#0')
  })
})

describe('reconcile()（生命周期 4/5：REST 为准源对账）', () => {
  it('未知轮（刷新/新标签页首屏）：以 2.5 全量种子化', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'completed',
      answer_md: '完整答案',
      followups: ['回看追问'],
      finished_at: '2026-11-01T08:12:11Z',
    }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.status).toBe('completed')
    expect(turn.answer_md).toBe('完整答案')
    expect(turn.followups).toEqual(['回看追问'])
  })

  it('终态轮：answer_md 以 REST 为准源替换；cancel_reason/incognito 双源对账', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    store.applyEvent(TURN_ID, wire(1, 'token', { delta: '流式增量' }))
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'canceled',
      answer_md: 'REST 权威答案',
      cancel_reason: 'user',
      incognito: true,
    }))
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.answer_md).toBe('REST 权威答案')
    expect(turn.cancelReason).toBe('user')
    expect(turn.incognito).toBe(true)
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
  })

  it('运行中轮对账：answer_md 保留流式增量（token 不落库、REST 运行中为空串——不可倒退清空）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    store.applyEvent(TURN_ID, wire(1, 'token', { delta: '流式增量' }))
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running', answer_md: '', sources: [] }))
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.answer_md).toBe('流式增量')
  })

  it('运行中轮对账：生成中集合按状态校准保留（生命周期 12 reconcile 同口径）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running' }))
    await store.reconcile(TURN_ID)
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
  })

  it('compactSeq 为传输层域：对账不重置（REST 无 context_compact 信息）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'deep')
    store.applyEvent(TURN_ID, wire(12, 'context_compact', { summarized_messages: 1, released_tokens: 1, retained_tokens: 1, offloaded_files: [] }))
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running', mode: 'deep' }))
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.compactSeq).toBe(12)
  })

  it('export_available 对账回写 exportAvailable（批次 6：AnswerActions「导出报告」门控数据源；SSE 无对应事件、仅 2.5 对账双源）', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'completed', export_available: true }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.exportAvailable).toBe(true)

    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'completed', export_available: false }))
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.exportAvailable).toBe(false)
  })

  it('失败轮对账：errorMsg=TurnError.message 文本（镜像勘误——2.5 error 为对象形态 {code,message,stage_key?}，非 string；直写会渲染 [object Object]）', async () => {
    mockedGet.mockResolvedValueOnce(
      makeDetail({
        status: 'failed',
        error: { code: '500301', message: '研究超时，已降级结束', stage_key: 'synthesis' },
      }),
    )
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.status).toBe('failed')
    expect(turn.errorMsg).toBe('研究超时，已降级结束')
    expect(typeof turn.errorMsg).toBe('string')
    expect(turn.errorMsg).not.toContain('object')
  })

  it('error=null 轮不受影响（errorMsg 恒 null）；stage_key 缺省形态同样只取 message', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'completed', error: null }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.errorMsg).toBeNull()

    // 后端 exclude_none 序列化形态：stage_key 键可省——只消费 message 不受影响
    mockedGet.mockResolvedValueOnce(
      makeDetail({ status: 'failed', error: { code: '500101', message: '模型调用失败' } }),
    )
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.errorMsg).toBe('模型调用失败')
  })

  it('B23 回看回填：2.5 stages[].thinking 按 (stage_key, 段序) 回填 thinkingByStage（恢复三口径②——REST 为准源）', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'completed',
      stages: [
        { stage_key: 'write', status: 'done', label: '', started_at: null, ended_at: null, duration_ms: null, thinking: '旧 write 段思考' },
        { stage_key: 'write', status: 'done', label: '综合中', started_at: null, ended_at: null, duration_ms: null, thinking: '新 write 段思考' },
        { stage_key: 'plan', status: 'done', label: '规划', started_at: null, ended_at: null, duration_ms: null },
      ],
    }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.thinkingByStage['write#0']).toBe('旧 write 段思考')
    expect(turn.thinkingByStage['write#1']).toBe('新 write 段思考')
    expect(turn.thinkingByStage['plan#0']).toBeUndefined() // 无思考链阶段省略键→零回填（不产空段）
    // stageFromRecord 归一与保留：label 空串→undefined（回落 i18n 静态名）、非空 label/detail/thinking 保留
    expect(turn.stages[0]!.label).toBeUndefined()
    expect(turn.stages[1]!.label).toBe('综合中')
    expect(turn.stages[0]!.thinking).toBe('旧 write 段思考')
    expect(turn.stages[0]!.segId).toBe('write#0')
    expect(turn.stages[1]!.segId).toBe('write#1')
  })

  it('B23 运行中轮对账（2.5 无 thinking 键）：不清空已收流式段缓冲（流式域保留先例）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'deep')
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'write', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'thinking', { delta: '流式增量', stage_key: 'write' }))
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running', stages: [{ stage_key: 'write', status: 'running', label: '综合中', started_at: null, ended_at: null, duration_ms: null }] }))
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.thinkingByStage['write#0']).toBe('流式增量')
  })
})

describe('M7 文件生成区（frontend-api.md §4 v1.56 REQ-077：fileGenState/generatedFiles/fileGenActive 三字段双源）', () => {
  async function seeded() {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    return store
  }

  /** ArtifactBrief 冻结五键合法条目（api.d.ts:682；artifact_id 为 v4 版本位合法值）——显式注解收敛字面量（评审 P1：artifact_type 宽化 string 致 TS2322） */
  const brief: ArtifactBrief = {
    artifact_id: 'b0af0003-0000-4000-8000-000000000003',
    artifact_type: 'file_gen',
    filename: '环境配置指南.pdf',
    content_type: 'application/pdf',
    size_bytes: 1200,
  }

  it('种子缺省：fileGenState=idle / generatedFiles=[] / fileGenActive=false（非文件轮三帧均不到达=区零渲染）', async () => {
    const store = await seeded()
    const turn = store.turns[TURN_ID]!
    expect(turn.fileGenState).toBe('idle')
    expect(turn.generatedFiles).toEqual([])
    expect(turn.fileGenActive).toBe(false)
  })

  it('stage(file_gen) 三态流转：running→running+fileGenActive、done→done、failed→failed（§3 stage 行 v1.56 四态映射）', async () => {
    const store = await seeded()
    // 非 file_gen 阶段不激活（主判据=存在 stage(file_gen) 帧）
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'rewrite', status: 'running' }))
    expect(store.turns[TURN_ID]!.fileGenActive).toBe(false)
    store.applyEvent(TURN_ID, wire(2, 'stage', { stage_key: 'file_gen', status: 'running', label: '生成文件' }))
    expect(store.turns[TURN_ID]!.fileGenState).toBe('running')
    expect(store.turns[TURN_ID]!.fileGenActive).toBe(true)
    store.applyEvent(TURN_ID, wire(3, 'stage', { stage_key: 'file_gen', status: 'done', detail: '已生成 1 个文件' }))
    expect(store.turns[TURN_ID]!.fileGenState).toBe('done')
    store.applyEvent(TURN_ID, wire(4, 'stage', { stage_key: 'file_gen', status: 'failed', detail: '文件生成失败（脚本执行出错）' }))
    expect(store.turns[TURN_ID]!.fileGenState).toBe('failed')
    // 帧仍在时间线——fileGenActive 互斥判读持续成立（失败区仍渲染、FollowupChips 仍互斥）
    expect(store.turns[TURN_ID]!.fileGenActive).toBe(true)
  })

  it('fileGenActive 口径钉注（shadow 轮）：rewrite extra.file_gen_intent.needs=true 但零 stage(file_gen) 帧 → false（互斥判读不误伤 shadow 轮——REQ-076，followups 正常）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'stage', {
      stage_key: 'rewrite',
      status: 'done',
      extra: { file_gen_intent: { needs: true, kind: 'pdf', mode: 'shadow' } },
    }))
    const turn = store.turns[TURN_ID]!
    expect(turn.fileGenActive).toBe(false)
    expect(turn.fileGenState).toBe('idle')
    expect(turn.generatedFiles).toEqual([])
  })

  it('done 有 artifacts：Array 守卫+isArtifactBrief 逐项过滤写入 generatedFiles + fileGenState=done（§3 done 行 v1.56：键存在且非空→写入）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'file_gen', status: 'running' }))
    const malformedId = { ...brief, artifact_id: 'not-a-uuid' }
    store.applyEvent(TURN_ID, wire(9, 'done', {
      finish: 'completed',
      degraded: false,
      degraded_reason: null,
      duration_ms: 100,
      source_count: 0,
      artifacts: [brief, malformedId, 'junk'],
    }))
    const turn = store.turns[TURN_ID]!
    expect(turn.generatedFiles).toEqual([brief])
    expect(turn.fileGenState).toBe('done')
  })

  it('done artifacts 键缺席/空/全畸形：不改该轮既有态（失败形态 done(finish=completed) 无 artifacts 键——api.md §7.4；failed 态保持）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'file_gen', status: 'failed', detail: '文件生成失败（产物登记失败）' }))
    // 键缺席（api.md §7.4 失败形态逐字节）
    store.applyEvent(TURN_ID, wire(9, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 100, source_count: 0 }))
    let turn = store.turns[TURN_ID]!
    expect(turn.fileGenState).toBe('failed')
    expect(turn.generatedFiles).toEqual([])
    // 键存在但空数组 / 全畸形条目（过滤后空）→ 同口径不改既有态（非法静默丢弃先例）
    store.applyEvent(TURN_ID, wire(10, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 100, source_count: 0, artifacts: [] }))
    store.applyEvent(TURN_ID, wire(11, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 100, source_count: 0, artifacts: ['junk'] }))
    turn = store.turns[TURN_ID]!
    expect(turn.fileGenState).toBe('failed')
    expect(turn.generatedFiles).toEqual([])
    // 非法载荷仍推进 lastSeq（游标与内容分离，丢弃不卡重放门）
    expect(turn.lastSeq).toBe(11)
  })

  it('reconcile 双源 2.5 artifacts：终态回写 generatedFiles+fileGenState=done+fileGenActive（回看/刷新恢复通道）', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'completed',
      stages: [
        { stage_key: 'rewrite', status: 'done', started_at: null, ended_at: null, duration_ms: null },
        { stage_key: 'write', status: 'done', label: '综合中', started_at: null, ended_at: null, duration_ms: null },
        { stage_key: 'file_gen', status: 'done', label: '生成文件', started_at: null, ended_at: null, duration_ms: null },
      ],
      artifacts: [brief],
    }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.generatedFiles).toEqual([brief])
    expect(turn.fileGenState).toBe('done')
    expect(turn.fileGenActive).toBe(true)
  })

  it('reconcile shadow 轮（2.5 无 artifacts 键、零 file_gen 帧）：idle/[]/false——intent 留痕键不激活互斥', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'completed',
      stages: [
        { stage_key: 'rewrite', status: 'done', started_at: null, ended_at: null, duration_ms: null, extra: { file_gen_intent: { needs: true, kind: 'pdf', mode: 'shadow' } } },
        { stage_key: 'write', status: 'done', label: '综合中', started_at: null, ended_at: null, duration_ms: null },
      ],
    }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.fileGenState).toBe('idle')
    expect(turn.generatedFiles).toEqual([])
    expect(turn.fileGenActive).toBe(false)
  })

  it('reconcile 失败子因映射：errors[] code=file_gen_failed → fileGenState=failed（§4 v1.56：失败原因取子因枚举条目，非 stage detail 文案解析）', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'completed',
      stages: [
        { stage_key: 'rewrite', status: 'done', started_at: null, ended_at: null, duration_ms: null },
        { stage_key: 'file_gen', status: 'failed', label: '文件生成失败', started_at: null, ended_at: null, duration_ms: null, detail: '文件生成失败（脚本执行出错）' },
      ],
      errors: [{ code: 'file_gen_failed', stage: 'file_gen', count: 1 }],
    }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.fileGenState).toBe('failed')
    expect(turn.generatedFiles).toEqual([])
    expect(turn.fileGenActive).toBe(true)
  })

  it('reconcile 失败判据双源兜底：stage failed 帧缺席但 errors[] 含 file_gen_failed → 仍 failed（errors 权威，§2.5 errors 为准源）；errors 无 file_gen_failed（他域诊断）→ 不误置', async () => {
    // errors 权威兜底：file_gen 帧缺席的失败投影
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'completed',
      stages: [{ stage_key: 'write', status: 'done', started_at: null, ended_at: null, duration_ms: null }],
      errors: [{ code: 'file_gen_failed', stage: 'file_gen', count: 1 }],
    }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.fileGenState).toBe('failed')

    // 他域诊断（code_exec_failed）不误置 fileGenState
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'completed',
      stages: [{ stage_key: 'write', status: 'done', started_at: null, ended_at: null, duration_ms: null }],
      errors: [{ code: 'code_exec_failed', stage: 'code_exec', count: 1 }],
    }))
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.fileGenState).toBe('idle')
    expect(turn.fileGenActive).toBe(false)
  })

  // ===== #4 清偿（P2）：取消/失败轮 spinner 卡死收口（评审 finding #4）——终态 done 无
  // artifacts 时 running 段态残留 = 永转 spinner（区无法消失）。finish=canceled/failed 收口
  // 'idle'；file_gen 段自身 failed 语义不变（仅收口 running 悬挂态）；成功轮不受影响。 =====
  it('done(finish=canceled) 无 artifacts：fileGenState running→idle 收口（区消失不卡死）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'file_gen', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'done', {
      finish: 'canceled',
      degraded: false,
      degraded_reason: null,
      duration_ms: 100,
      source_count: 0,
      cancel_reason: 'user',
    }))
    const turn = store.turns[TURN_ID]!
    expect(turn.fileGenState).toBe('idle')
    expect(turn.generatedFiles).toEqual([])
    expect(turn.status).toBe('canceled')
  })

  it('done finish=failed（契约值域外运行时防线——api.md §7.2 done 值域无 failed，轮级失败经 reconcile 权威承载）：running→idle 收口', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'file_gen', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'done', { finish: 'failed', degraded: false, degraded_reason: null, duration_ms: 100, source_count: 0 }))
    expect(store.turns[TURN_ID]!.fileGenState).toBe('idle')
  })

  it('file_gen 段自身失败语义不变：stage(file_gen,failed) 后 done(finish=failed) 保持 failed（收口仅限 running 悬挂态）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'file_gen', status: 'failed', detail: '文件生成失败（脚本执行出错）' }))
    store.applyEvent(TURN_ID, wire(2, 'done', { finish: 'failed', degraded: false, degraded_reason: null, duration_ms: 100, source_count: 0 }))
    const turn = store.turns[TURN_ID]!
    expect(turn.fileGenState).toBe('failed')
    expect(turn.fileGenActive).toBe(true)
  })

  it('成功轮不受影响：running→done(finish=completed) 带 artifacts 仍置 done（收口不触及成功路径）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'file_gen', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 100, source_count: 0, artifacts: [brief] }))
    expect(store.turns[TURN_ID]!.fileGenState).toBe('done')
    expect(store.turns[TURN_ID]!.generatedFiles).toEqual([brief])
  })

  it('reconcile 终态轮 running 残行：权威回落 idle（canceled 截断于 file_gen 执行中 + 真失败轮 error→关流→对账 status=failed 两路径——spinner 不得跨终态存活）', async () => {
    // ① 取消轮：2.5 权威 status=canceled + running 残行
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'canceled',
      stages: [{ stage_key: 'file_gen', status: 'running', label: '生成文件', started_at: null, ended_at: null, duration_ms: null }],
    }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.fileGenState).toBe('idle')

    // ② 轮级失败轮（SSE error 后关流，REST 权威 status=failed + running 残行）
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'failed',
      stages: [{ stage_key: 'file_gen', status: 'running', label: '生成文件', started_at: null, ended_at: null, duration_ms: null }],
    }))
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.fileGenState).toBe('idle')
  })

  it('reconcile 运行中轮 running 段行：保持 running（流式中对账不误收口——回归守卫）', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'running',
      stages: [{ stage_key: 'file_gen', status: 'running', label: '生成文件', started_at: null, ended_at: null, duration_ms: null }],
    }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.fileGenState).toBe('running')
  })

  it('reconcile 轮级 failed+file_gen 段 failed 行：保持 failed（失败语义不变——非 running 悬挂态）', async () => {
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'failed',
      stages: [{ stage_key: 'file_gen', status: 'failed', label: '文件生成失败', started_at: null, ended_at: null, duration_ms: null, detail: '文件生成失败（脚本执行出错）' }],
    }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.fileGenState).toBe('failed')
  })
})

describe('subscribe 对账失败兜底（P2：裸 void reconcile 加 catch）', () => {
  it('onClosed 收口对账失败：sseState 复位 idle + toast 首次失败一次 + 非终态轮重试收敛', async () => {
    vi.useFakeTimers()
    try {
      mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
      const store = useTurnStore()
      await store.ask('测试问题', 'fast')
      const callbacks = capturedCallbacks()
      callbacks.onStateChange('connected')
      expect(store.sseState).toBe('connected')
      mockedGet.mockRejectedValueOnce(new Error('net down'))
      callbacks.onClosed({ afterError: true, duringHold: false })
      await vi.advanceTimersByTimeAsync(0)
      expect(store.sseState).toBe('idle') // ① 连接态复位
      expect(mockedToast).toHaveBeenCalledTimes(1) // ② toast 兜底（失败链仅首次）
      expect(mockedToast.mock.calls[0]?.[0]).toBe('网络异常，请稍后重试')
      expect(store.turns[TURN_ID]!.status).toBe('running') // 首败未收敛
      // ③ 有限重试：第 1 次重试成功 → 终态收敛、生成中集合移除
      mockedGet.mockResolvedValueOnce(makeDetail({ status: 'failed', error: { code: '500301', message: 'boom' } }))
      await vi.advanceTimersByTimeAsync(10_000)
      expect(store.turns[TURN_ID]!.status).toBe('failed')
      expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('重试耗尽（初败 + 3 次重试全败）：GET 至多 4 次、toast 仅一次；生成中集合移除 + errorMsg 兜底（不永卡指示器；状态字段仍以 REST 为准源）', async () => {
    vi.useFakeTimers()
    try {
      mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
      const store = useTurnStore()
      await store.ask('测试问题', 'fast')
      const callbacks = capturedCallbacks()
      mockedGet.mockRejectedValue(new Error('net down'))
      callbacks.onClosed({ afterError: true, duringHold: false })
      await vi.advanceTimersByTimeAsync(60_000)
      expect(mockedGet).toHaveBeenCalledTimes(4) // 初次 + 3 次有限重试
      expect(mockedToast).toHaveBeenCalledTimes(1) // 失败链只提示一次（防 toast 雪崩）
      expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false) // 指示器不再永转
      expect(store.turns[TURN_ID]!.errorMsg).not.toBeNull() // 错误条可见（失败语义不吞）
      expect(store.turns[TURN_ID]!.status).toBe('running') // 未伪造本地终态（REST 为准源契约不破）
    } finally {
      vi.useRealTimers()
    }
  })

  it('done 路径对账失败：同样复位连接态 + toast 兜底（生命周期 4 收口）', async () => {
    vi.useFakeTimers()
    try {
      mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
      const store = useTurnStore()
      await store.ask('测试问题', 'fast')
      const callbacks = capturedCallbacks()
      mockedGet.mockRejectedValueOnce(new Error('net down'))
      callbacks.onEvent(wire(9, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1, source_count: 0 }))
      await vi.advanceTimersByTimeAsync(0)
      expect(store.sseState).toBe('idle')
      expect(mockedToast).toHaveBeenCalledTimes(1)
      expect(store.turns[TURN_ID]!.status).toBe('completed') // done 事件已本地置终态 → 无需重试
      await vi.advanceTimersByTimeAsync(60_000)
      expect(mockedGet).toHaveBeenCalledTimes(1) // 终态已收敛：不重试
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('B13 拒答轮（error code=403002 内容安全拒绝）：等待关闭标记 + 终态收口', () => {
  const REFUSAL_MSG = '您的提问涉及敏感内容，本轮无法作答。'

  /** ask 建轮种子（本 describe 自持一份——作用域独立） */
  async function seeded() {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    return store
  }

  it('error(403002)：errorMsg/errorCode 写入 + refusalPendingClose 置位 + 节点标 failed；status 与生成中集合不动（等待关闭中）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'rewrite', status: 'running' }))
    store.applyEvent(TURN_ID, wire(2, 'error', { code: '403002', message: REFUSAL_MSG, stage_key: 'rewrite' }))
    const turn = store.turns[TURN_ID]!
    expect(turn.errorMsg).toBe(REFUSAL_MSG)
    expect(turn.errorCode).toBe('403002')
    expect(turn.refusalPendingClose).toBe(true)
    expect(turn.stages.find((s) => s.stage_key === 'rewrite')!.status).toBe('failed') // 时间线既有 failed 渲染承担
    expect(turn.status).toBe('running')
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
  })

  it('其它错误码（500201）：refusalPendingClose 不置位（既有 error 路径零行为变化）', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(2, 'error', { code: '500201', message: '全部搜索源不可用', stage_key: 'search' }))
    const turn = store.turns[TURN_ID]!
    expect(turn.errorCode).toBe('500201')
    expect(turn.refusalPendingClose).toBe(false)
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
  })

  it('onClosed 且 refusalPendingClose（流关闭未见 done）：生成中集合立即移除 + REST 对账收敛 failed + sseState 复位 idle（无重连横幅语义）', async () => {
    vi.useFakeTimers()
    try {
      const store = await seeded()
      store.applyEvent(TURN_ID, wire(2, 'error', { code: '403002', message: REFUSAL_MSG, stage_key: 'rewrite' }))
      mockedGet.mockResolvedValueOnce(
        makeDetail({ status: 'failed', duration_ms: 4800, error: { code: '403002', message: REFUSAL_MSG, stage_key: 'rewrite' } }),
      )
      const callbacks = capturedCallbacks()
      callbacks.onClosed({ afterError: true, duringHold: false })

      // 终态收口①：生成中集合立即清除（不等对账回写）
      expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
      // 终态收口②：连接态复位 idle（ReconnectBanner 只在 reconnecting 显示 → 不显）
      expect(store.sseState).toBe('idle')
      // 终态收口③：REST 对账收敛权威终态（status=failed + 403002 温和卡双源 errorCode 回填）
      await vi.advanceTimersByTimeAsync(0)
      const turn = store.turns[TURN_ID]!
      expect(turn.status).toBe('failed')
      expect(turn.errorMsg).toBe(REFUSAL_MSG)
      expect(turn.errorCode).toBe('403002')
    } finally {
      vi.useRealTimers()
    }
  })

  it('防御：403002 后 done 仍到达 → 既有终态逻辑走（status 随 finish、生成中集合清除）；onClosed 因终态不再二次对账', async () => {
    const store = await seeded()
    store.applyEvent(TURN_ID, wire(2, 'error', { code: '403002', message: REFUSAL_MSG, stage_key: 'rewrite' }))
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'degraded', degraded: true, degraded_reason: 'source_failure' }))
    const callbacks = capturedCallbacks()
    callbacks.onEvent(wire(9, 'done', { finish: 'degraded', degraded: true, degraded_reason: 'source_failure', duration_ms: 1200, source_count: 0 }))
    await vi.waitFor(() => expect(store.turns[TURN_ID]!.status).toBe('degraded'))
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
    // done 已置终态 → onClosed（即使 afterError=true 语义到达）不再触发对账
    mockedGet.mockClear()
    callbacks.onClosed({ afterError: true, duringHold: false })
    expect(mockedGet).not.toHaveBeenCalled()
  })
})

describe('seq 持久化节流（P3：persistSeq 200ms 一次；控制事件/终态立即落）', () => {
  it('delta 事件窗口内节流跳过（内存 lastSeq 照常推进）；控制事件/终态立即落', async () => {
    vi.useFakeTimers()
    try {
      const store = useTurnStore()
      mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
      await store.ask('测试问题', 'fast')
      const key = `ai-search.seq.${TURN_ID}`
      const stored = (): { lastSeq: number; compactSeq: number } =>
        JSON.parse(sessionStorage.getItem(key)!) as { lastSeq: number; compactSeq: number }
      store.applyEvent(TURN_ID, wire(1, 'token', { delta: 'a' }))
      expect(stored()).toEqual({ lastSeq: 1, compactSeq: 0 }) // 首写立即（上次落盘为 0 时刻）
      store.applyEvent(TURN_ID, wire(2, 'token', { delta: 'b' }))
      expect(store.turns[TURN_ID]!.lastSeq).toBe(2) // 内存照常推进
      expect(stored()).toEqual({ lastSeq: 1, compactSeq: 0 }) // 200ms 窗口内节流跳过
      await vi.advanceTimersByTimeAsync(200)
      store.applyEvent(TURN_ID, wire(3, 'sources', { batch: [], total: 0 }))
      expect(stored()).toEqual({ lastSeq: 3, compactSeq: 0 }) // 控制事件立即落
      store.applyEvent(TURN_ID, wire(4, 'token', { delta: 'c' }))
      expect(stored()).toEqual({ lastSeq: 3, compactSeq: 0 }) // 刚落过 → 窗口内跳过
      store.applyEvent(TURN_ID, wire(9, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1, source_count: 0 }))
      expect(stored()).toEqual({ lastSeq: 9, compactSeq: 0 }) // 终态立即落（崩溃恢复游标不落后于终态）
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('compactSeq 刷新恢复（v1.30 OQ-35：sessionStorage 双值游标 + resolveFromSeq 判定矩阵）', () => {
  const key = `ai-search.seq.${TURN_ID}`

  /** ask 建轮种子（本 describe 自持——作用域独立） */
  async function seeded(mode: 'fast' | 'deep' = 'deep'): Promise<ReturnType<typeof useTurnStore>> {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', mode)
    return store
  }

  it('context_compact 即时落盘双值（节流窗口内也立即写——compactSeq 是重放边界判定依据，不得落后）', async () => {
    vi.useFakeTimers()
    try {
      const store = await seeded('deep')
      store.applyEvent(TURN_ID, wire(1, 'token', { delta: 'a' })) // 首写立即 {lastSeq:1,compactSeq:0}
      store.applyEvent(TURN_ID, wire(2, 'token', { delta: 'b' })) // 200ms 窗口内节流跳过（内存 lastSeq=2）
      expect(JSON.parse(sessionStorage.getItem(key)!)).toEqual({ lastSeq: 1, compactSeq: 0 })
      store.applyEvent(TURN_ID, wire(3, 'context_compact', { summarized_messages: 2, released_tokens: 100, retained_tokens: 50, offloaded_files: [] }))
      // context_compact 即时落盘：节流窗口不拦截 + compactSeq 同帧入值（applyEvent 主 persistSeq
      // 调用先于 switch 写 compactSeq → case 内二次 immediate 落盘兜住同帧性）
      expect(JSON.parse(sessionStorage.getItem(key)!)).toEqual({ lastSeq: 3, compactSeq: 3 })
      expect(store.turns[TURN_ID]!.compactSeq).toBe(3)
    } finally {
      vi.useRealTimers()
    }
  })

  it('压缩后普通事件只推 lastSeq、compactSeq 保留（{lastSeq:5, compactSeq:3}）', async () => {
    vi.useFakeTimers()
    try {
      const store = await seeded('deep')
      store.applyEvent(TURN_ID, wire(3, 'context_compact', { summarized_messages: 1, released_tokens: 1, retained_tokens: 1, offloaded_files: [] }))
      expect(JSON.parse(sessionStorage.getItem(key)!)).toEqual({ lastSeq: 3, compactSeq: 3 })
      await vi.advanceTimersByTimeAsync(200) // 出节流窗
      store.applyEvent(TURN_ID, wire(5, 'sources', { batch: [], total: 0 }))
      expect(JSON.parse(sessionStorage.getItem(key)!)).toEqual({ lastSeq: 5, compactSeq: 3 })
    } finally {
      vi.useRealTimers()
    }
  })

  it('判定矩阵①（v1.32 P2-1 收口）：运行中轮 REST answer_md 为空 → REST 承载不了被跳过区间 → 刷新后 fromSeq=0 全量重放（增量续传丢帧修复，等效批次 5 刷新行为；deep 分段报告持久化立项另议前口径不变）', async () => {
    sessionStorage.setItem(key, JSON.stringify({ lastSeq: 15, compactSeq: 12 }))
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running', mode: 'deep', answer_md: '' }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(0)
  })

  it('判定矩阵①′准入成立：REST answer_md 非空（终态权威已落库、可承载被跳过区间）→ 刷新后 fromSeq=15 增量续传', async () => {
    sessionStorage.setItem(key, JSON.stringify({ lastSeq: 15, compactSeq: 12 }))
    mockedGet.mockResolvedValueOnce(
      makeDetail({ status: 'degraded', mode: 'deep', answer_md: 'REST 权威报告正文' }),
    )
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(15)
  })

  it('refresh 后渲染完整性（防回归）：无准入证据 → fromSeq=0 → 服务端首连全量重放重建（重放段含 compact 边界与刷新前正文，无丢帧）', async () => {
    sessionStorage.setItem(key, JSON.stringify({ lastSeq: 15, compactSeq: 12 }))
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running', mode: 'deep', answer_md: '' }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(0)
    // 服务端首连恒全量重放：按原始轨迹重放 seq 1..15（context_compact@12 为原轮压缩边界）
    const callbacks = capturedCallbacks()
    for (let seq = 1; seq <= 11; seq++) callbacks.onEvent(wire(seq, 'token', { delta: `段${seq}` }))
    callbacks.onEvent(
      wire(12, 'context_compact', { summarized_messages: 2, released_tokens: 100, retained_tokens: 50, offloaded_files: [] }),
    )
    for (let seq = 13; seq <= 15; seq++) callbacks.onEvent(wire(seq, 'token', { delta: `段${seq}` }))
    // 渲染完整性：刷新前已流式正文（1..11）+ compact 后正文（13..15）全部在位、游标收敛
    const expected =
      Array.from({ length: 11 }, (_, i) => `段${i + 1}`).join('') +
      Array.from({ length: 3 }, (_, i) => `段${i + 13}`).join('')
    expect(store.turns[TURN_ID]!.answer_md).toBe(expected)
    expect(store.turns[TURN_ID]!.compactSeq).toBe(12)
    expect(store.turns[TURN_ID]!.lastSeq).toBe(15)
  })

  it('判定矩阵②记录缺失放弃：JSON 仅 {lastSeq:9}（compactSeq 键缺席）→ 放弃增量 fromSeq=0（REST 全量对账后重订阅）', async () => {
    sessionStorage.setItem(key, JSON.stringify({ lastSeq: 9 }))
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running', mode: 'deep' }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(0)
  })

  it('判定矩阵②′compactSeq:0 视同无记录（未发生压缩的轮不携带口径合规证据——fast 轮刷新恒全量重放不回退）', async () => {
    sessionStorage.setItem(key, JSON.stringify({ lastSeq: 9, compactSeq: 0 }))
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running' }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(0)
  })

  it('判定矩阵③compactSeq>基线（落盘防御形态）→ 放弃增量 fromSeq=0', async () => {
    sessionStorage.setItem(key, JSON.stringify({ lastSeq: 5, compactSeq: 9 }))
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running', mode: 'deep' }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(0)
  })

  it('判定矩阵④旧纯数字形态兼容（批次 5 前单值游标）→ 视同 compactSeq 无记录 → 放弃增量 fromSeq=0', async () => {
    sessionStorage.setItem(key, '15')
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running', mode: 'deep' }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(0)
  })

  it('同页路径保真：内存 lastSeq 为基线（落盘游标 ≤ 内存时零行为变化——fast 轮路由切回 fromSeq=内存值）', async () => {
    const store = await seeded('fast')
    store.applyEvent(TURN_ID, wire(1, 'token', { delta: 'a' }))
    store.applyEvent(TURN_ID, wire(5, 'sources', { batch: [], total: 0 }))
    mockedSubscribe.mockClear()
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(5)
  })
})

describe('subscribe()（生命周期 5/11：fromSeq 门与防双连接）', () => {
  it('已有流式状态的轮（路由切回）：fromSeq=turn.lastSeq（本页内容含 ≤lastSeq 增量）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    store.applyEvent(TURN_ID, wire(5, 'token', { delta: 'x' }))
    mockedSubscribe.mockClear()
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(5)
  })

  it('刷新后新页（turn.lastSeq=0）：fromSeq=0 全量重放重建（原生 EventSource 无法首连带头，幂等重建）', async () => {
    sessionStorage.setItem(`ai-search.seq.${TURN_ID}`, '9')
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'running', answer_md: '' }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(0)
  })

  it('本地游标早于 compactSeq（v1.4）：放弃增量、fromSeq=0 全量对账重建', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'deep')
    const turn = store.turns[TURN_ID]!
    turn.compactSeq = 20 // 模拟 context_compact 记录在案的边界（> lastSeq 的形态防御）
    turn.lastSeq = 5
    mockedSubscribe.mockClear()
    store.subscribe(TURN_ID)
    expect(mockedSubscribe.mock.calls[0]![0].fromSeq).toBe(0)
  })

  it('未知轮不订阅（编排层须先 reconcile）', () => {
    const store = useTurnStore()
    store.subscribe(TURN_ID)
    expect(mockedSubscribe).not.toHaveBeenCalled()
  })

  it('sseState 映射：connected/reconnecting 直传；held/closed/connecting → idle', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    const callbacks = capturedCallbacks()
    const cases: [TurnStreamState, 'connected' | 'reconnecting' | 'idle'][] = [
      ['connected', 'connected'],
      ['reconnecting', 'reconnecting'],
      ['held', 'idle'],
      ['closed', 'idle'],
      ['connecting', 'idle'],
    ]
    for (const [transport, expected] of cases) {
      callbacks.onStateChange(transport)
      expect(store.sseState).toBe(expected)
    }
  })

  it('onClosed（异常收口）且轮非终态 → 触发 REST 对账；终态轮不再对账', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    const callbacks = capturedCallbacks()
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'failed', error: { code: '500301', message: 'boom' } }))
    callbacks.onClosed({ afterError: true, duringHold: false })
    await vi.waitFor(() => expect(store.turns[TURN_ID]!.status).toBe('failed'))

    mockedGet.mockClear()
    store.applyEvent(TURN_ID, wire(9, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1, source_count: 0 }))
    callbacks.onClosed({ afterError: false, duringHold: false })
    expect(mockedGet).not.toHaveBeenCalled()
  })

  it('done 到达即对账（生命周期 4；v1.9 注：对账照旧在 done 到达时执行）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    const callbacks = capturedCallbacks()
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'completed', answer_md: 'REST 答案' }))
    callbacks.onEvent(wire(9, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1, source_count: 0 }))
    await vi.waitFor(() => expect(store.turns[TURN_ID]!.answer_md).toBe('REST 答案'))
  })

  it('closeStream（路由切走）：传输层注册表关闭 + liveTurnId/sseState 复位', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    store.closeStream(TURN_ID)
    expect(mockedClose).toHaveBeenCalledWith(TURN_ID)
    expect(store.liveTurnId).toBeNull()
    expect(store.sseState).toBe('idle')
  })
})

describe('cancel()（§2.7：running 与 queued 同入口）', () => {
  it('POST cancel 端点并透传响应', async () => {
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID, status: 'canceling' })
    const store = useTurnStore()
    const data = await store.cancel(TURN_ID)
    expect(mockedPost).toHaveBeenCalledWith(`/api/v1/turns/${TURN_ID}/cancel`)
    expect(data.status).toBe('canceling')
  })
})

describe('calibrateThread()（生命周期 12：进入页面/切回以 2.3 turns[].status 校准生成中集合）', () => {
  it('存在 running/queued → 加入；全终态 → 移除', () => {
    const store = useTurnStore()
    store.calibrateThread(THREAD_ID, ['completed', 'running'])
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
    store.calibrateThread(THREAD_ID, ['completed', 'canceled'])
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
  })
})

describe('done.memory_saved 数据形态就绪（M5 toast 数据，无痕轮恒无）', () => {
  it('done 携带 memory_saved>0 时记录；缺省（无痕轮/未携带）为 null', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    store.applyEvent(TURN_ID, wire(9, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1, source_count: 0 }))
    expect(store.turns[TURN_ID]!.memorySaved).toBeNull()
    store.applyEvent(TURN_ID, wire(10, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 1, source_count: 0, memory_saved: 2 }))
    expect(store.turns[TURN_ID]!.memorySaved).toBe(2)
  })
})

describe('regenerate()（v1.26 REQ-063/A47：§3 生命周期 14 / api.md §2.12）', () => {
  /** 来源 fixture（degraded-with-sources 轮：ref_no 稳定不变——regenerate 不重检索） */
  const SOURCE_A = {
    source_id: 'f00d0001-0000-4000-8000-000000000001',
    ref_no: 1,
    source_type: 'web' as const,
    title: '来源一',
    url: 'https://a.example.com/x',
    snippet: '…',
    score: 0.9,
    snapshot_available: false,
    kb_doc_id: null,
  }

  /** ask 建轮种子（与派发表 describe 同构；本 describe 自持一份——作用域独立） */
  async function seededFast(mode: 'fast' | 'deep' = 'fast') {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', mode)
    return store
  }

  /**
   * 同页路径种子：ask 建轮后走完一轮流至 degraded 终态（lastSeq=5、渲染态就位、
   * 生成中集合已随 done 移除）——用户在答案页看到降级横幅后点「重新生成」的现场。
   */
  async function seededDegraded(mode: 'fast' | 'deep' = 'fast') {
    const store = await seededFast(mode)
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'rewrite', status: 'done' }))
    store.applyEvent(TURN_ID, wire(2, 'sources', { batch: [SOURCE_A], total: 1 }))
    store.applyEvent(TURN_ID, wire(3, 'token', { delta: '旧答案片段' }))
    store.applyEvent(TURN_ID, wire(4, 'error', { code: '500101', message: '综合失败', stage_key: 'write' }))
    store.applyEvent(TURN_ID, wire(5, 'done', { finish: 'degraded', degraded: true, degraded_reason: 'source_failure', duration_ms: 6100, source_count: 1 }))
    return { store, turn: store.turns[TURN_ID]! }
  }

  it('成功（api.md §2.12）：POST regenerate → 状态置 running + 清空渲染态（answer_md/thinking/旧终态展示字段）+ 生成中集合回归 + 重订阅（fromSeq=lastSeq 幂等门）', async () => {
    const { store } = await seededDegraded()
    const turn = store.turns[TURN_ID]!
    expect(turn.status).toBe('degraded')
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID, status: 'running' })

    await store.regenerate(TURN_ID)

    expect(mockedPost).toHaveBeenCalledWith(`/api/v1/turns/${TURN_ID}/regenerate`)
    expect(turn.status).toBe('running')
    expect(turn.answer_md).toBe('')
    expect(turn.thinkingByStage).toEqual({}) // 本种子无思考链：段缓冲恒空（v1.49 段归属取代整轮 thinking_md）
    expect(turn.errorMsg).toBeNull()
    expect(turn.degradedReason).toBeNull()
    expect(turn.durationMs).toBeNull()
    // 不重检索：sources/stages 保留（api.md §2.12——时间线按 stage(write,running) 就地重渲）
    expect(turn.sources).toHaveLength(1)
    expect(turn.stages.some((s) => s.stage_key === 'rewrite' && s.status === 'done')).toBe(true)
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
    // 重订阅：第二次 subscribeTurn 调用，fromSeq=lastSeq=5（旧轨迹传输层幂等丢弃）、fast 轮保活照旧
    expect(mockedSubscribe).toHaveBeenCalledTimes(2)
    expect(mockedSubscribe.mock.calls[1]![0].fromSeq).toBe(5)
    expect(mockedSubscribe.mock.calls[1]![0].holdAfterDone).toBe(true)
  })

  it('fresh-page 重放门（生命周期 14）：内存 lastSeq=0 但 sessionStorage 落盘游标在 → fromSeq=落盘值（同标签页刷新后点重新生成，旧轨迹传输层丢弃）', async () => {
    sessionStorage.setItem(`ai-search.seq.${TURN_ID}`, '7')
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'fast')
    const turn = store.turns[TURN_ID]!
    // 刷新形态模拟：内存 lastSeq=0、终态 degraded（REST 对账重建后即此形态）
    turn.status = 'degraded'
    turn.answer_md = '旧答案片段'
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID, status: 'running' })

    await store.regenerate(TURN_ID)

    expect(turn.lastSeq).toBe(7)
    expect(mockedSubscribe.mock.calls[1]![0].fromSeq).toBe(7)
    expect(turn.answer_md).toBe('')
    expect(turn.status).toBe('running')
  })

  it('fresh-page 重放门（JSON 双值游标形态·OQ-35）：sessionStorage {lastSeq:7,compactSeq:5} → fromSeq=7（compact 记录在案不阻塞重放门，readStoredSeq 兼容双形态）', async () => {
    sessionStorage.setItem(`ai-search.seq.${TURN_ID}`, JSON.stringify({ lastSeq: 7, compactSeq: 5 }))
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('测试问题', 'deep')
    const turn = store.turns[TURN_ID]!
    turn.status = 'degraded'
    turn.answer_md = '旧答案片段'
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID, status: 'running' })

    await store.regenerate(TURN_ID)

    expect(turn.lastSeq).toBe(7)
    expect(mockedSubscribe.mock.calls[1]![0].fromSeq).toBe(7)
    expect(turn.answer_md).toBe('')
    expect(turn.status).toBe('running')
  })

  it('deep 轮同路径（v1.30 放开 mode∈{fast,deep}，frontend-api.md §3 生命周期 14 deep 形态注）：清空渲染态 + 生成中回归 + 重订阅 holdAfterDone=false（deep done 即 close，L13 仅 fast 保活）', async () => {
    const { store, turn } = await seededDegraded('deep')
    expect(turn.status).toBe('degraded')
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID, status: 'running' })

    await store.regenerate(TURN_ID)

    expect(turn.status).toBe('running')
    expect(turn.answer_md).toBe('')
    expect(turn.thinkingByStage).toEqual({}) // 同上：种子无思考链、段缓冲恒空
    expect(turn.degradedReason).toBeNull()
    expect(turn.sources).toHaveLength(1) // 不重检索：sources 保留（api.md §2.12 deep 重放起点=write）
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
    expect(mockedSubscribe).toHaveBeenCalledTimes(2)
    expect(mockedSubscribe.mock.calls[1]![0].fromSeq).toBe(5)
    expect(mockedSubscribe.mock.calls[1]![0].holdAfterDone).toBe(false)
  })

  it('幂等门保留：regenerate 后旧 done/error（seq ≤ lastSeq）丢弃——状态不被旧终态拉回、生成中不移除、不触发对账', async () => {
    const { store } = await seededDegraded()
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID, status: 'running' })
    await store.regenerate(TURN_ID)
    mockedGet.mockClear()

    // 全量重放泄漏到派发层的旧轨迹（seq ≤ lastSeq=5）：控制事件被 seq 门丢弃
    store.applyEvent(TURN_ID, wire(4, 'error', { code: '500101', message: '综合失败', stage_key: 'write' }))
    store.applyEvent(TURN_ID, wire(5, 'done', { finish: 'degraded', degraded: true, degraded_reason: 'source_failure', duration_ms: 6100, source_count: 1 }))

    const turn = store.turns[TURN_ID]!
    expect(turn.status).toBe('running')
    expect(turn.errorMsg).toBeNull()
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
    expect(mockedGet).not.toHaveBeenCalled() // 旧 done 不触发 2.5 对账
  })

  it('清空重渲边界（生命周期 14 判读核心）：新 stage(write,running) 到达且答案区已有渲染态 → 清空重新累积（重放旧 token 泄漏路径兜底）', async () => {
    const { store } = await seededDegraded()
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID, status: 'running' })
    await store.regenerate(TURN_ID)

    // 新标签页全量重放形态：旧 token（delta 通道豁免 seq 门）先再累积
    store.applyEvent(TURN_ID, wire(3, 'token', { delta: '旧答案片段' }))
    expect(store.turns[TURN_ID]!.answer_md).toBe('旧答案片段')
    // 新一轮渲染边界到达 → 清空答案区
    store.applyEvent(TURN_ID, wire(10, 'stage', { stage_key: 'write', status: 'running', label: '综合中' }))
    expect(store.turns[TURN_ID]!.answer_md).toBe('')
    // 边界后新 token 正常累积；write 节点就地重渲 running（F1：新段 write#1 行为最新行，
    // 旧段 write#0 行保留 failed 语义不变）
    store.applyEvent(TURN_ID, wire(11, 'token', { delta: '新答案' }))
    expect(store.turns[TURN_ID]!.answer_md).toBe('新答案')
    const writeRows = store.turns[TURN_ID]!.stages.filter((s) => s.stage_key === 'write')
    expect(writeRows).toHaveLength(2)
    expect(writeRows[0]).toMatchObject({ segId: 'write#0', status: 'failed' })
    expect(writeRows[1]).toMatchObject({ segId: 'write#1', status: 'running' })
  })

  it('边界规则零误伤：常规首轮流 stage(write,running) 到达时答案区为空 → 条件不成立零清空', async () => {
    const store = await seededFast()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'rewrite', status: 'done' }))
    store.applyEvent(TURN_ID, wire(2, 'stage', { stage_key: 'write', status: 'running', label: '综合中' }))
    store.applyEvent(TURN_ID, wire(3, 'token', { delta: '正常流答案' }))
    expect(store.turns[TURN_ID]!.answer_md).toBe('正常流答案')
  })

  it('二次 done（seq > lastSeq）：终态置位 + 生成中移除 + 2.5 对账（REST 为准源，answer_md 原地更新）', async () => {
    const { store } = await seededDegraded()
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID, status: 'running' })
    await store.regenerate(TURN_ID)
    const callbacks = capturedCallbacks() // 第二次 subscribeTurn = regenerate 订阅
    mockedGet.mockResolvedValueOnce(makeDetail({ status: 'completed', answer_md: 'REST 新答案', duration_ms: 9400 }))

    callbacks.onEvent(wire(10, 'stage', { stage_key: 'write', status: 'running', label: '综合中' }))
    callbacks.onEvent(wire(11, 'token', { delta: '新答案' }))
    callbacks.onEvent(wire(20, 'done', { finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 9400, source_count: 1 }))
    await vi.waitFor(() => expect(store.turns[TURN_ID]!.answer_md).toBe('REST 新答案'))

    const turn = store.turns[TURN_ID]!
    expect(turn.status).toBe('completed')
    expect(turn.degradedReason).toBeNull()
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
    expect(mockedGet).toHaveBeenCalledWith(`/api/v1/turns/${TURN_ID}`)
  })

  it('新标签页全量重放（v1.49 段归属语义）：旧 thinking 归旧段 write#0 保留 → 边界清答案区+新段清位 → 新 thinking 落 write#1 无拼接', async () => {
    // 原始流含 thinking（§7.2：write 期穿插；error 置 write failed）；lastSeq=7
    const store = await seededFast()
    store.applyEvent(TURN_ID, wire(1, 'stage', { stage_key: 'rewrite', status: 'done' }))
    store.applyEvent(TURN_ID, wire(2, 'sources', { batch: [SOURCE_A], total: 1 }))
    store.applyEvent(TURN_ID, wire(3, 'stage', { stage_key: 'write', status: 'running', label: '综合中' }))
    store.applyEvent(TURN_ID, wire(4, 'token', { delta: '旧答案' }))
    store.applyEvent(TURN_ID, wire(5, 'thinking', { delta: '旧思考' }))
    store.applyEvent(TURN_ID, wire(6, 'error', { code: '500101', message: '综合失败', stage_key: 'write' }))
    store.applyEvent(TURN_ID, wire(7, 'done', { finish: 'degraded', degraded: true, degraded_reason: 'source_failure', duration_ms: 6100, source_count: 1 }))
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID, status: 'running' })
    await store.regenerate(TURN_ID)

    // 新标签页形态（落盘游标缺席，重放门=0）：旧 delta（豁免 seq 门）再累积——thinking 按段归属 write#0
    store.applyEvent(TURN_ID, wire(4, 'token', { delta: '旧答案' }))
    store.applyEvent(TURN_ID, wire(5, 'thinking', { delta: '旧思考' }))
    expect(store.turns[TURN_ID]!.answer_md).toBe('旧答案')
    // 泄漏重放使 write#0 瞬时重复拼接（delta 通道豁免 seq 门的防御路径形态）——终态由 reconcile
    // REST 权威回填收敛（段归属的结构性优势：每段均有 2.5 权威值，无 v1.4 整轮混排持久化问题）
    expect(store.turns[TURN_ID]!.thinkingByStage['write#0']).toBe('旧思考旧思考')

    // 新一轮渲染边界到达（write failed→running = 段序推进 write#1）：清答案区 + 新段清位；
    // 旧段 write#0 保留待 reconcile 收敛（§2.5 regenerate 口径——原时间线+追加段）
    store.applyEvent(TURN_ID, wire(10, 'stage', { stage_key: 'write', status: 'running', label: '综合中' }))
    expect(store.turns[TURN_ID]!.answer_md).toBe('')
    expect(store.turns[TURN_ID]!.thinkingByStage['write#1']).toBeUndefined()
    // F1 修复：追加行（write#0 failed 行保留 + write#1 running 行追加）——旧段行不再被就地改写
    const writeRows = store.turns[TURN_ID]!.stages.filter((s) => s.stage_key === 'write')
    expect(writeRows).toHaveLength(2)
    expect(writeRows[0]).toMatchObject({ segId: 'write#0', status: 'failed' })
    expect(writeRows[1]).toMatchObject({ segId: 'write#1', status: 'running', label: '综合中' })

    // 新代 thinking/token 从零重累积进 write#1，与旧段互不干扰
    store.applyEvent(TURN_ID, wire(11, 'thinking', { delta: '新思考' }))
    store.applyEvent(TURN_ID, wire(12, 'token', { delta: '新答案' }))
    expect(store.turns[TURN_ID]!.thinkingByStage['write#1']).toBe('新思考')
    expect(store.turns[TURN_ID]!.answer_md).toBe('新答案')

    // 二次 done 对账：REST 权威按 (stage_key, 段序) 回填——泄漏拼接被权威值覆写收敛
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'degraded',
      degraded: true,
      degraded_reason: 'source_failure',
      answer_md: 'REST 新答案',
      stages: [
        { stage_key: 'write', status: 'done', started_at: null, ended_at: null, duration_ms: null, thinking: '旧思考' },
        { stage_key: 'write', status: 'done', started_at: null, ended_at: null, duration_ms: null, thinking: '新思考' },
      ],
    }))
    await store.reconcile(TURN_ID)
    expect(store.turns[TURN_ID]!.thinkingByStage['write#0']).toBe('旧思考')
    expect(store.turns[TURN_ID]!.thinkingByStage['write#1']).toBe('新思考')
  })

  it('对账簿记重建（B23 复核 P2）：对账重建两段 write 轮后再收 regenerate 的 stage(write,running)——三行共存（write#0/#1 不被覆盖、write#0 思考链不被误删、新段 write#2 追加）', async () => {
    // 刷新/新标签页形态：REST 对账重建已 regenerate 轮（stages 含 write#0/write#1，终态带思考链）
    mockedGet.mockResolvedValueOnce(makeDetail({
      status: 'degraded',
      degraded: true,
      degraded_reason: 'source_failure',
      answer_md: 'REST 旧答案',
      stages: [
        { stage_key: 'write', status: 'done', started_at: null, ended_at: null, duration_ms: null, thinking: '首段思考' },
        { stage_key: 'write', status: 'done', started_at: null, ended_at: null, duration_ms: null, thinking: '次段思考' },
      ],
    }))
    const store = useTurnStore()
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    // 对账后簿记重建：终态轮无 running 段（runningSeg 清位）
    expect(turn.runningSeg).toBeNull()

    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID, status: 'running' })
    await store.regenerate(TURN_ID)
    // 二次 regenerate 的新 running 帧：段序自 REST 既有最大序号顺延 → 追加 write#2 行（不覆写旧行）
    store.applyEvent(TURN_ID, wire(10, 'stage', { stage_key: 'write', status: 'running', label: '综合中' }))

    const writeRows = turn.stages.filter((s) => s.stage_key === 'write')
    expect(writeRows).toHaveLength(3)
    expect(writeRows[0]).toMatchObject({ segId: 'write#0', status: 'done' })
    expect(writeRows[1]).toMatchObject({ segId: 'write#1', status: 'done' })
    expect(writeRows[2]).toMatchObject({ segId: 'write#2', status: 'running', label: '综合中' })
    // REST 回填的既有段思考链不被清空重渲边界分支误删（「原时间线+追加段」口径）
    expect(turn.thinkingByStage['write#0']).toBe('首段思考')
    expect(turn.thinkingByStage['write#1']).toBe('次段思考')
    expect(turn.thinkingByStage['write#2']).toBeUndefined() // 新段清位
    // 新段 thinking delta 落 write#2（簿记顺延生效）
    store.applyEvent(TURN_ID, wire(11, 'thinking', { delta: '新段思考', stage_key: 'write' }))
    expect(turn.thinkingByStage['write#2']).toBe('新段思考')
  })

  it('409006（进行中重复点击/前置不满足）：toast 服务端 message + 状态不清空不订阅（轮保持原终态可再次点击）', async () => {
    const { store } = await seededDegraded()
    const turn = store.turns[TURN_ID]!
    normalizeState.message = '轮次不支持重新生成'
    mockedPost.mockRejectedValueOnce(new Error('409006'))

    await expect(store.regenerate(TURN_ID)).resolves.toBeUndefined()

    expect(mockedToast).toHaveBeenCalledTimes(1)
    expect(mockedToast).toHaveBeenCalledWith('轮次不支持重新生成')
    expect(turn.status).toBe('degraded')
    expect(turn.answer_md).toBe('旧答案片段')
    expect(turn.degradedReason).toBe('source_failure')
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
    expect(mockedSubscribe).toHaveBeenCalledTimes(1) // 仅 ask 时的订阅，无重订阅
  })

  it('404001 同 toast 链路（归属校验落败同口径）', async () => {
    const { store } = await seededDegraded()
    normalizeState.message = '资源不存在'
    mockedPost.mockRejectedValueOnce(new Error('404001'))

    await store.regenerate(TURN_ID)

    expect(mockedToast).toHaveBeenCalledWith('资源不存在')
    expect(store.turns[TURN_ID]!.status).toBe('degraded')
    expect(mockedSubscribe).toHaveBeenCalledTimes(1)
  })

  it('未知轮：无 POST 无副作用', async () => {
    const store = useTurnStore()
    await store.regenerate('00000000-0000-4000-8000-000000000000')
    expect(mockedPost).not.toHaveBeenCalled()
    expect(mockedToast).not.toHaveBeenCalled()
  })
})

describe('fixture 一致性（镜像锁死：TURN_ID_FAST 序列可被本 store 直接消费）', () => {
  it('turnDetails fixture 的线程/轮 id 与本测试常量同构（防 fixture 漂移）', () => {
    expect(THREAD_ID_FAST).toBe(THREAD_ID)
    expect(TURN_ID_FAST).toBe(TURN_ID)
  })
})
