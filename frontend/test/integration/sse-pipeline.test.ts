/**
 * test/integration/sse-pipeline.test.ts — SSE 管线联装测试（frontend-api.md §9 fixture 优先）。
 *
 * 联装形态：
 *   - 传输层真身（@/sse/turnStream 不 mock）+ store 真身；REST（@/api/client）mock；
 *     原生 EventSource 以 vi.stubGlobal 注入 MockEventSource（jsdom 无 EventSource）。
 *   - fast §7.4 序列走完整传输链路（含合帧/终态冲刷/done 对账/保活窗口收口）；
 *   - deep §7.4 序列经 applyEvent 单入口联装（§3 派发表投影断言）；
 *   - A13 断线重连补帧：mock EventSource 模拟中断恢复（原生重连 + 全量重放重叠去重 + 前端退避接管）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { apiGet, apiPost } from '@/api/client'
import {
  approvalPreviewFixtures,
  TURN_ID_AWAITING,
  TURN_ID_DIRECT,
  turnDetailDeepCompleted,
  turnDetailDirectCompleted,
  turnDetailDirectWithFollowups,
  turnDetailFastApproved,
  turnDetailFastAwaiting,
  turnDetailFastCompleted,
} from '@/mocks/turnDetails'
import {
  approvalRequestedSequence,
  approvalResumeSequence,
  deepSequence,
  deepThinkingSequence,
  directFollowupsEvent,
  directSequence,
  fastSequence,
  SSE_SEQUENCE_THREAD_ID,
} from '@/mocks/sseSequences'
import { peekTurnStream } from '@/sse/turnStream'
import { useTurnStore } from '@/stores/turn'
import type { SseWireEvent, TurnDetail } from '@/types/api'

import { MockEventSource, ES_READY_STATE } from '../helpers/mockEventSource'

vi.mock('@/api/client', () => ({
  API_BASE_URL: '', // 同源相对路径（buildTurnStreamUrl 消费）
  apiPost: vi.fn(),
  apiGet: vi.fn(),
  apiPut: vi.fn(),
  apiPatch: vi.fn(),
  apiDelete: vi.fn(),
  apiDownload: vi.fn(),
  // turnStore 失败兜底链消费（safeReconcile → normalizeError）——mock 面与 store import 面同构
  normalizeError: () => ({ name: 'ApiError', code: 'network_error', message: '网络异常，请稍后重试' }),
}))

const mockedPost = vi.mocked(apiPost)
const mockedGet = vi.mocked(apiGet)

const THREAD_ID = SSE_SEQUENCE_THREAD_ID
const TURN_ID_FAST = fastSequence[0]!.data.turn_id
const TURN_ID_DEEP = deepSequence[0]!.data.turn_id

/** ③ followups 追加样例条目（判别收窄——联合 data 不随运行时断言收窄，§8.9 纪律） */
const DIRECT_FOLLOWUPS_ITEMS = (() => {
  if (directFollowupsEvent.event !== 'followups') throw new Error('③ 样例应为 followups 事件')
  return directFollowupsEvent.data.items
})()

/** wire fixture → EventSource 线格帧 */
function toFrames(events: SseWireEvent[]) {
  return events.map((e) => ({ id: e.id, type: e.event, data: JSON.stringify(e.data) }))
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  sessionStorage.clear()
  vi.clearAllMocks()
  vi.useFakeTimers()
  MockEventSource.reset()
  vi.stubGlobal('EventSource', MockEventSource)
  // rAF → setTimeout(16)（fake timers 可推进；streaming-buffer 规则 8 的测试等价物）
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => setTimeout(() => cb(0), 16))
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('fast §7.4 序列（transport 全链路：两段式 → 合帧 → done 对账 → 保活收口）', () => {
  it('POST 建轮 + GET 订阅 → 序列投影 → done REST 权威 → followups 收口关闭', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_FAST, status: 'running' })
    mockedGet.mockResolvedValueOnce(turnDetailFastCompleted)
    const store = useTurnStore()
    await store.ask('LangGraph 的 Send API 和 Router 的区别？', 'fast')

    const es = MockEventSource.instances[0]!
    expect(es.url).toContain(`/api/v1/turns/${TURN_ID_FAST}/events`)
    es.open()
    // 第一段：seq 1..9（done 止）——followups 留待保活窗口第二段派发
    for (const f of toFrames(fastSequence.filter((w) => w.id <= 9))) es.dispatch(f)

    // done 已同步冲刷 token 缓冲并触发对账（REST 为准源——fixture answer_md 与流式拼接刻意不同，替换可观测）
    await vi.waitFor(() => {
      expect(store.turns[TURN_ID_FAST]!.status).toBe('completed')
      expect(store.turns[TURN_ID_FAST]!.answer_md).toBe(turnDetailFastCompleted.answer_md)
    })
    const turn = store.turns[TURN_ID_FAST]!
    expect(turn.question).toBe('LangGraph 的 Send API 和 Router 的区别？')
    expect(turn.sources.map((s) => s.ref_no)).toEqual([1])
    // v1.12 键可省：fast images 条目仅 url，不伪造缺键
    expect(turn.images).toEqual([{ url: 'https://example.com/architecture.png' }])
    expect(Object.hasOwn(turn.images[0]!, 'title')).toBe(false)
    // 时间线投影：对账后以 2.5 stages[] 为准（终态全 done；流式期的 running 快照已被 REST 权威替换）
    expect(turn.stages.map((s) => [s.stage_key, s.status])).toEqual([
      ['rewrite', 'done'],
      ['search', 'done'],
      ['write', 'done'],
    ])
    expect(turn.lastSeq).toBe(9)
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
    // OQ-35 v1.30：单键 JSON 双值游标（fast 轮无压缩 → compactSeq 0=视同无记录）
    expect(JSON.parse(sessionStorage.getItem(`ai-search.seq.${TURN_ID_FAST}`)!)).toEqual({ lastSeq: 9, compactSeq: 0 })

    // done 后保活窗口（生命周期 13，fast 轮）：连接未关
    expect(es.closedByClient).toBe(false)
    // 收口①：followups 到达 → 写入该轮 → close
    es.dispatch({ id: 10, type: 'followups', data: JSON.stringify(fastSequence[9]!.data) })
    expect(turn.followups).toEqual(['Send API 的失败分支怎么处理？', 'Router 的条件边怎么写？', '两者能在一张图里混用吗？'])
    expect(es.closedByClient).toBe(true)
    expect(peekTurnStream(TURN_ID_FAST)).toBeUndefined()
  })
})

describe('direct §7.4 序列（v1.15 免检索直答：两节点时间线 + 零来源投影 + L13 保活收口）', () => {
  it('① 序列投影：时间线仅 rewrite/write、sources/images 恒空、done 对账 source_count=0', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_DIRECT, status: 'running' })
    const store = useTurnStore()
    await store.ask('你好，请介绍一下你自己', 'fast')

    const es = MockEventSource.instances[0]!
    expect(es.url).toContain(`/api/v1/turns/${TURN_ID_DIRECT}/events`)
    es.open()
    // 中段（seq 1..3）：rewrite running→done + write running——两节点、无 search、无来源/图片
    for (const f of toFrames(directSequence.filter((w) => w.id <= 3))) es.dispatch(f)
    vi.advanceTimersByTime(2000)
    const turn = store.turns[TURN_ID_DIRECT]!
    expect(turn.stages.map((s) => [s.stage_key, s.status])).toEqual([
      ['rewrite', 'done'],
      ['write', 'running'],
    ])
    expect(turn.sources).toEqual([])
    expect(turn.images).toEqual([])

    // 尾段（seq 4..7）：token → write done → done(completed, source_count=0) → 对账（REST 权威）
    mockedGet.mockResolvedValueOnce(turnDetailDirectCompleted)
    for (const f of toFrames(directSequence.filter((w) => w.id >= 4))) es.dispatch(f)
    await vi.waitFor(() => expect(turn.status).toBe('completed'))
    expect(turn.answer_md).toBe(turnDetailDirectCompleted.answer_md)
    expect(turn.sources).toEqual([]) // direct 轮零来源（2.5 对账同口径）
    expect(turn.images).toEqual([])
    expect(turn.stages.find((s) => s.stage_key === 'rewrite')?.extra?.strategy).toBe('direct') // 留痕随 2.5 重建投影
    expect(turn.lastSeq).toBe(7)
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)

    // ③ L13 保活窗口（fast 轮 done 后不主动 close）→ followups 到达写入 → 收口① close
    expect(es.closedByClient).toBe(false)
    es.dispatch({ id: directFollowupsEvent.id, type: directFollowupsEvent.event, data: JSON.stringify(directFollowupsEvent.data) })
    expect(turn.followups).toEqual(DIRECT_FOLLOWUPS_ITEMS)
    expect(es.closedByClient).toBe(true)
  })

  it('② direct 回看对账：2.5 sources=[] 种子化投影（回看态同口径零来源）', async () => {
    mockedGet.mockResolvedValueOnce(turnDetailDirectWithFollowups)
    const store = useTurnStore()
    await store.reconcile(TURN_ID_DIRECT)
    const turn = store.turns[TURN_ID_DIRECT]!
    expect(turn.status).toBe('completed')
    expect(turn.sources).toEqual([])
    expect(turn.images).toEqual([])
    expect(turn.stages.map((s) => [s.stage_key, s.status])).toEqual([
      ['rewrite', 'done'],
      ['write', 'done'],
    ])
    expect(turn.followups).toEqual(DIRECT_FOLLOWUPS_ITEMS) // 回看态双源回填（REST 事实源）
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
  })
})

describe('deep §7.4 序列（applyEvent 单入口联装：§3 派发表投影）', () => {
  it('回看种子化后重放全序列：双缓冲/compactSeq/时间线/sources 排序/images 全键/终态', async () => {
    // 路由切回路径（生命周期 5/11）：先 2.5 对账种子化（运行中），再重放序列
    mockedGet.mockResolvedValueOnce({
      ...turnDetailFastCompleted,
      turn_id: TURN_ID_DEEP,
      mode: 'deep',
      status: 'running',
      answer_md: '',
      finished_at: null,
      // 回看种子化只承载 2.5 已持久化投影——流式内容（token/thinking/流中阶段态）清零，
      // 由随后的序列重放重建（防 fast 基座的 stages/sources 残留）
      sources: [],
      images: [],
      stages: [],
    })
    const store = useTurnStore()
    await store.reconcile(TURN_ID_DEEP)
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)

    for (const wire of deepSequence) store.applyEvent(TURN_ID_DEEP, wire)
    const turn = store.turns[TURN_ID_DEEP]!

    // token/thinking 双缓冲（v1.4→v1.49 段归属）：thinking 独立缓冲，绝不混入 answer_md；
    // v1.4 旧事件形态（delta 缺 stage_key）回退当前 running 段（seq 13 write-running → write#0）
    expect(turn.answer_md).toBe('# 调研报告\n\n## 摘要\n\n两框架的取舍集中在...\n\n## 取舍对比\n\n见 [1] [2]。')
    expect(turn.thinkingByStage['write#0']).toBe('先比较两框架的事件模型差异，再定位 Send 的扇出语义…引用编号需与 sources 面板对齐。')
    expect(turn.stages.find((s) => s.stage_key === 'write')!.segId).toBe('write#0')
    // context_compact（仅 deep）：重放边界记录
    expect(turn.compactSeq).toBe(12)
    expect(turn.compactAt).toBe('2026-11-01T08:13:50Z')
    // sources：三批次按 ref_no 排序合并；kb 来源徽标数据在位
    expect(turn.sources.map((s) => [s.ref_no, s.source_type])).toEqual([
      [1, 'web'],
      [2, 'kb'],
      [3, 'web'],
    ])
    // images：全键条目（v1.12 键可省的另一形态）
    expect(turn.images).toEqual([
      { url: 'https://example.com/compare-chart.png', source_url: 'https://example.com/compare-page', title: '对比图表', width: 1200, height: 750 },
    ])
    // 时间线状态机：plan→search→read→reflect→write 各键就地推进
    expect(turn.stages.map((s) => [s.stage_key, s.status])).toEqual([
      ['plan', 'done'],
      ['search', 'running'],
      ['read', 'done'],
      ['reflect', 'done'],
      ['write', 'done'],
    ])
    expect(turn.stages.find((s) => s.stage_key === 'read')!.progress).toEqual({ current: 6, total: 6 })
    expect(turn.stages.find((s) => s.stage_key === 'write')!.extra).toEqual({ sections: 5 })
    expect(turn.stages.find((s) => s.stage_key === 'search')!.extra?.subagents?.map((a) => a.status)).toEqual(['done', 'running', 'running'])
    // 终态
    expect(turn.status).toBe('completed')
    expect(turn.lastSeq).toBe(21)
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)

    // 重放幂等（控制事件 seq ≤ lastSeq 幂等丢弃——同 ref_no 不重复插、stages 不重复、lastSeq 不回退）
    for (const wire of deepSequence.filter((w) => w.event !== 'token' && w.event !== 'thinking')) {
      store.applyEvent(TURN_ID_DEEP, wire)
    }
    expect(turn.sources.map((s) => s.ref_no)).toEqual([1, 2, 3])
    expect(turn.stages.map((s) => s.stage_key)).toEqual(['plan', 'search', 'read', 'reflect', 'write'])
    expect(turn.lastSeq).toBe(21)
    expect(turn.compactSeq).toBe(12)
  })
})

describe('B23 阶段思考链 v1.52 两形态联装（deepThinkingSequence：段键 delta 归属 + 聚合帧替换）', () => {
  it('plan/reflect 一次性全文 delta 各自成段、write 流式 delta 被聚合帧整体替换（终态=权威全文）；三段折叠区数据面就位', async () => {
    const store = useTurnStore()
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_DEEP, status: 'running' })
    await store.ask('深度问题', 'deep')
    for (const wire of deepThinkingSequence) store.applyEvent(TURN_ID_DEEP, wire)
    const turn = store.turns[TURN_ID_DEEP]!
    // v1.54 扩面：plan/reflect 段各自成段（一次性全文 delta 落各自段缓冲）
    expect(turn.thinkingByStage['plan#0']).toBe('先拆解为四个子课题：生态成熟度、性能基准、成本模型与迁移路径。')
    expect(turn.thinkingByStage['reflect#0']).toBe('成本对比维度证据不足，需要补搜两家厂商的公开报价数据。')
    // write 段：「先 delta 后聚合帧」终态=聚合帧权威全文（整体替换，非拼接）
    expect(turn.thinkingByStage['write#0']).toBe('先比较两框架的事件模型差异，再定位 Send 的扇出语义…（聚合帧权威全文）')
    expect(turn.answer_md).toBe('# 调研报告\n\n## 摘要\n\n两框架的取舍集中在...')
    // 段标识与 Timeline 行锚定一致（StageThinkingDisclosure 按 segId 取数）
    expect(turn.stages.find((s) => s.stage_key === 'plan')!.segId).toBe('plan#0')
    expect(turn.stages.find((s) => s.stage_key === 'reflect')!.segId).toBe('reflect#0')
    expect(turn.stages.find((s) => s.stage_key === 'write')!.segId).toBe('write#0')
    expect(turn.status).toBe('completed')
  })
})

describe('deep regenerate 形态（api.md §7.4 v1.28 / frontend-api.md §3 生命周期 14 deep 形态注：transport 全链路）', () => {
  /** 一次 regenerate 的续推帧（api.md §7.4 v1.28 deep 重放起点=write：旧轨迹由服务端重放，二次 write 段接力） */
  function regenerateFrames(turnId: string) {
    return [
      { id: 22, type: 'stage', data: JSON.stringify({ seq: 22, turn_id: turnId, ts: '2026-11-01T08:15:00Z', stage_key: 'write', status: 'running', label: '综合中' }) },
      { id: 23, type: 'token', data: JSON.stringify({ seq: 23, turn_id: turnId, ts: '2026-11-01T08:15:01Z', delta: '重新生成的新报告正文。' }) },
      { id: 24, type: 'done', data: JSON.stringify({ seq: 24, turn_id: turnId, ts: '2026-11-01T08:15:10Z', finish: 'completed', degraded: false, degraded_reason: null, duration_ms: 9400, source_count: 3, usage: { total_tokens: 9000, cost_usd: 0.009 } }) },
    ]
  }

  it('旧序列重放 → 二次 stage(write,running)→token→done：重放门丢弃旧轨迹、sources 保留、write 就地重渲、二次 done 对账 + deep done 即 close（不保活）', async () => {
    // 回看种子化（运行中 deep）→ 完整旧序列至 done(seq 21) → completed
    mockedGet.mockResolvedValueOnce({
      ...turnDetailFastCompleted,
      turn_id: TURN_ID_DEEP,
      mode: 'deep',
      status: 'running',
      answer_md: '',
      finished_at: null,
      sources: [],
      images: [],
      stages: [],
    })
    const store = useTurnStore()
    await store.reconcile(TURN_ID_DEEP)
    store.subscribe(TURN_ID_DEEP) // 回看运行中轮订阅（生命周期 5/11）

    const es1 = MockEventSource.instances[0]!
    es1.open()
    mockedGet.mockResolvedValueOnce(turnDetailDeepCompleted) // 第一轮 done 对账（REST 权威——先排队，done 同步触发对账）
    for (const f of toFrames(deepSequence)) es1.dispatch(f)
    await vi.waitFor(() => expect(store.turns[TURN_ID_DEEP]!.status).toBe('completed'))
    expect(store.turns[TURN_ID_DEEP]!.lastSeq).toBe(21)
    expect(JSON.parse(sessionStorage.getItem(`ai-search.seq.${TURN_ID_DEEP}`)!)).toEqual({ lastSeq: 21, compactSeq: 12 })

    // regenerate：deep 轮走同一路径（v1.30 放开）；重放门抬升 = max(内存 21, 落盘 21) = 21
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID_DEEP, status: 'running' })
    await store.regenerate(TURN_ID_DEEP)
    const es2 = MockEventSource.instances[1]!
    expect(es2).toBeDefined()

    es2.open()
    // 旧序列全量重放（seq 1..21）：传输层 seq 门（fromSeq=21）整段丢弃——answer_md 不再累积旧 token
    // （门生效的行为证明：lastSeq 驻留 21、answer_md 空、sources 不被旧重放改写）
    for (const f of toFrames(deepSequence)) es2.dispatch(f)
    vi.advanceTimersByTime(2000)
    const turn = store.turns[TURN_ID_DEEP]!
    expect(turn.answer_md).toBe('')
    expect(turn.lastSeq).toBe(21)
    expect(turn.sources.map((s) => s.ref_no)).toEqual([1, 2]) // 不重检索：sources 保留（REST 对账权威）
    // 二次 write 段：同 stage_key 就地重渲（write done → running），旧轨迹零残留
    mockedGet.mockResolvedValueOnce(turnDetailDeepCompleted) // 二次 done 对账（先排队，done 同步触发对账）
    for (const f of regenerateFrames(TURN_ID_DEEP)) es2.dispatch(f)
    await vi.waitFor(() => expect(turn.status).toBe('completed'))
    expect(turn.answer_md).toBe(turnDetailDeepCompleted.answer_md) // 二次 done 对账 REST 权威（answer_md 原地更新）
    expect(turn.lastSeq).toBe(24)
    expect(JSON.parse(sessionStorage.getItem(`ai-search.seq.${TURN_ID_DEEP}`)!)).toEqual({ lastSeq: 24, compactSeq: 12 })
    expect(turn.compactSeq).toBe(12) // 旧轨迹 compact 边界随游标保留（重放丢弃不回写内存）
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
    // deep 轮 done 即 close（L13 保活仅 fast）——二次终态后连接已收口
    expect(es2.closedByClient).toBe(true)
    expect(peekTurnStream(TURN_ID_DEEP)).toBeUndefined()
  })

  it('regenerate 后新 stage(write,running) 且答案区已有渲染态（新标签页重放门=0 形态）：边界清空重新累积（§3 生命周期 14 清空重渲约定 transport 投影）', async () => {
    // fresh 页形态：落盘游标为 compact 口径合规的 deep 游标（批次 6 ④）→ 刷新续传 fromSeq=落盘 lastSeq
    sessionStorage.setItem(`ai-search.seq.${TURN_ID_DEEP}`, JSON.stringify({ lastSeq: 21, compactSeq: 12 }))
    mockedGet.mockResolvedValueOnce({ ...turnDetailDeepCompleted, status: 'degraded', degraded: true, degraded_reason: 'source_failure' })
    const store = useTurnStore()
    await store.reconcile(TURN_ID_DEEP) // 对账重建渲染态（answer_md=REST 终态正文）
    const turn = store.turns[TURN_ID_DEEP]!
    expect(turn.answer_md).toBe(turnDetailDeepCompleted.answer_md)

    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID_DEEP, status: 'running' })
    await store.regenerate(TURN_ID_DEEP)
    const es = MockEventSource.instances[0]!
    es.open()
    // 全量重放旧 token（新标签页重放门=0：regenerate 抬升为落盘 21——旧 token 仍被门丢弃）
    for (const f of toFrames(deepSequence.filter((w) => w.event === 'token'))) es.dispatch(f)
    vi.advanceTimersByTime(2000)
    expect(turn.answer_md).toBe('') // ≤21 旧 token 整段丢弃（重放幂等门）

    // 二次 write 段 + 新 token：正常累积；二次 done 兜底收束（digest 单块同构路径，此处 completed 形态）
    mockedGet.mockResolvedValueOnce(turnDetailDeepCompleted) // 二次 done 对账（先排队，done 同步触发对账）
    for (const f of regenerateFrames(TURN_ID_DEEP)) es.dispatch(f)
    await vi.waitFor(() => expect(turn.status).toBe('completed'))
    expect(turn.answer_md).toBe(turnDetailDeepCompleted.answer_md)
  })
})

describe('A13 断线重连补帧（mock EventSource 模拟中断恢复）', () => {
  it('原生重连：中断后全量重放重叠帧被 seq 门去重，token 无重复、补帧不丢', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_FAST, status: 'running' })
    const store = useTurnStore()
    await store.ask('q', 'fast')
    const es = MockEventSource.instances[0]!
    es.open()
    // 断线前：收到 seq 1..8（含 token 7/8——缓冲中，尚未 flush）
    const frames = toFrames(fastSequence.filter((w) => w.id <= 8))
    for (const f of frames) es.dispatch(f)
    es.fail(ES_READY_STATE.CONNECTING) // 原生自动重连路径（不 close、不重建实例）
    expect(es.closedByClient).toBe(false)
    es.open() // 原生重连成功（携带 Last-Event-ID 由浏览器原生行为完成）
    // 服务端重放重叠帧（seq ≤8——模拟无游标兜底形态）+ 续传帧；seq 门应丢弃重叠
    for (const f of toFrames(fastSequence.filter((w) => w.id <= 8))) es.dispatch(f)
    vi.advanceTimersByTime(2000) // 合帧 flush：追赶多帧直至清空
    const turn = store.turns[TURN_ID_FAST]!
    expect(turn.answer_md).toBe('Send API 用于**动态扇出**，Router 用于静态分支 [1]。') // 无重复拼接
    expect(turn.lastSeq).toBe(8)
    // 终态收口 + 对账
    mockedGet.mockResolvedValueOnce(turnDetailFastCompleted)
    es.dispatch(toFrames(fastSequence.filter((w) => w.id === 9))[0]!)
    await vi.waitFor(() => expect(turn.status).toBe('completed'))
    expect(turn.answer_md).toBe(turnDetailFastCompleted.answer_md)
    expect(store.sseState).toBe('idle') // held → idle（终态无 banner 语义）
  })

  it('前端退避接管：连续失败 1s 后重建新实例，续传帧照常投影', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_FAST, status: 'running' })
    const store = useTurnStore()
    await store.ask('q', 'fast')
    const es1 = MockEventSource.instances[0]!
    es1.open()
    for (const f of toFrames(fastSequence.filter((w) => w.id <= 3))) es1.dispatch(f)
    es1.fail(ES_READY_STATE.CONNECTING)
    es1.fail(ES_READY_STATE.CONNECTING) // 连续失败 → 接管
    expect(es1.closedByClient).toBe(true)
    expect(store.sseState).toBe('reconnecting')
    vi.advanceTimersByTime(1000)
    const es2 = MockEventSource.instances[1]!
    es2.open()
    // 新实例（无法携带 header）→ 服务端全量重放；seq 门（fromSeq=3）丢弃重叠
    for (const f of toFrames(fastSequence.filter((w) => w.id >= 1 && w.id <= 8))) es2.dispatch(f)
    vi.advanceTimersByTime(2000) // 合帧 flush：追赶多帧直至清空
    const turn = store.turns[TURN_ID_FAST]!
    expect(turn.stages.map((s) => s.stage_key)).toEqual(['rewrite', 'search', 'write'])
    expect(turn.answer_md).toBe('Send API 用于**动态扇出**，Router 用于静态分支 [1]。')
    expect(turn.lastSeq).toBe(8)
    expect(store.sseState).toBe('connected')
  })

  it('closeStream（路由切走，生命周期 11）：断流后后续帧不投影、注册表清空', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_FAST, status: 'running' })
    const store = useTurnStore()
    await store.ask('q', 'fast')
    const es = MockEventSource.instances[0]!
    es.open()
    es.dispatch(toFrames(fastSequence.filter((w) => w.id === 1))[0]!)
    expect(store.turns[TURN_ID_FAST]!.stages).toHaveLength(1)
    store.closeStream(TURN_ID_FAST)
    expect(es.closedByClient).toBe(true)
    expect(peekTurnStream(TURN_ID_FAST)).toBeUndefined()
    es.dispatch(toFrames(fastSequence.filter((w) => w.id === 7))[0]!) // 切走后到达的迟到帧
    expect(store.turns[TURN_ID_FAST]!.answer_md).toBe('')
    expect(store.liveTurnId).toBeNull()
  })
})

describe('queued 轮（生命周期 9：等待期仅心跳、无业务事件是预期）', () => {
  it('POST status=queued：种子化占位态 + 生成中集合 + 订阅照常建立', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_FAST, status: 'queued' })
    const store = useTurnStore()
    await store.followUp(THREAD_ID, '排队中的第二个问题', 'fast')
    const turn = store.turns[TURN_ID_FAST]!
    expect(turn.status).toBe('queued')
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
    expect(MockEventSource.instances).toHaveLength(1) // EventSource 照常建立
    const es = MockEventSource.instances[0]!
    es.open()
    vi.advanceTimersByTime(60_000) // 等待期静默（看门狗武装前不判超时重连）
    expect(MockEventSource.instances).toHaveLength(1)
    expect(es.closedByClient).toBe(false)
  })
})

describe('B13 拒答轮 403002 终态收口（transport+store 全链路：error+close 无 done）', () => {
  const REFUSAL_MSG = '您的提问涉及敏感内容，本轮无法作答。'

  /** 拒答轮线格帧（api.md §7.1 v1.10 例外形态：无部分内容 → error 后直接关闭、无 done；
   * 时间线 stage(rewrite, failed) 已由后端发射，按既有 Timeline failed 渲染） */
  function refusalFrames(turnId: string) {
    return [
      { id: 1, type: 'stage', data: JSON.stringify({ seq: 1, turn_id: turnId, ts: '2026-11-17T08:00:00Z', stage_key: 'rewrite', status: 'running', label: '改写意图' }) },
      { id: 2, type: 'stage', data: JSON.stringify({ seq: 2, turn_id: turnId, ts: '2026-11-17T08:00:01Z', stage_key: 'rewrite', status: 'failed' }) },
      { id: 3, type: 'error', data: JSON.stringify({ seq: 3, turn_id: turnId, ts: '2026-11-17T08:00:01Z', code: '403002', message: REFUSAL_MSG, stage_key: 'rewrite' }) },
    ]
  }

  /** 2.5 对账返回（拒答轮权威终态：failed + error 载荷 403002） */
  function refusalDetail(): TurnDetail {
    return {
      ...turnDetailFastCompleted,
      turn_id: TURN_ID_FAST,
      status: 'failed',
      answer_md: '',
      degraded: false,
      degraded_reason: null,
      error: { code: '403002', message: REFUSAL_MSG, stage_key: 'rewrite' },
      duration_ms: 4800,
      finished_at: '2026-11-17T08:00:05Z',
    }
  }

  it('error(403002)+close 无 done：生成中集合立即清除 + 不重连（无新 EventSource 实例）+ sseState 复位 idle + REST 对账收敛 failed', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_FAST, status: 'running' })
    const store = useTurnStore()
    await store.ask('敏感问题', 'fast')
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true)
    const es = MockEventSource.instances[0]!
    es.open()
    for (const f of refusalFrames(TURN_ID_FAST)) es.dispatch(f)

    const turn = store.turns[TURN_ID_FAST]!
    // error 照常交付：温和卡数据形态在位（渲染断言在 component/turn-block.test.ts）
    expect(turn.errorMsg).toBe(REFUSAL_MSG)
    expect(turn.errorCode).toBe('403002')
    expect(turn.refusalPendingClose).toBe(true)
    expect(turn.stages.map((s) => [s.stage_key, s.status])).toEqual([['rewrite', 'failed']]) // 时间线既有 failed 渲染
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true) // 等待关闭中：集合不动

    // 服务端按契约关闭（无 done）→ EventSource error（CONNECTING 形态即原生将自动重连的形态）
    mockedGet.mockResolvedValueOnce(refusalDetail()) // 终态收口④的 REST 权威（先挂——onClosed 触发对账）
    es.fail(ES_READY_STATE.CONNECTING)
    // 终态收口①：生成中集合立即清除（不等对账回写）
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
    // 终态收口②：不重连（A13 断线重连豁免——推进 60s 无新实例）+ 连接已 close
    expect(es.closedByClient).toBe(true)
    vi.advanceTimersByTime(60_000)
    expect(MockEventSource.instances).toHaveLength(1)
    // 终态收口③：sseState 复位 idle（ReconnectBanner 只在 reconnecting 显示 → 不显）
    expect(store.sseState).toBe('idle')
    // 终态收口④：REST 对账收敛权威终态
    await vi.waitFor(() => expect(turn.status).toBe('failed'))
    expect(turn.errorMsg).toBe(REFUSAL_MSG)
    expect(turn.errorCode).toBe('403002')
  })

  it('防御：error(403002) 后仍收到 done → 按既有终态逻辑走（status 随 finish、生成中集合清除、保活收口不变）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_FAST, status: 'running' })
    const store = useTurnStore()
    await store.ask('敏感问题', 'fast')
    const es = MockEventSource.instances[0]!
    es.open()
    for (const f of refusalFrames(TURN_ID_FAST)) es.dispatch(f)
    // 契约外防御形态：拒答 error 后 done 仍到达（degraded 收尾）
    mockedGet.mockResolvedValueOnce({
      ...turnDetailFastCompleted,
      status: 'degraded',
      degraded: true,
      degraded_reason: 'source_failure',
      error: { code: '403002', message: REFUSAL_MSG, stage_key: 'rewrite' },
    })
    es.dispatch({ id: 4, type: 'done', data: JSON.stringify({ seq: 4, turn_id: TURN_ID_FAST, ts: '2026-11-17T08:00:02Z', finish: 'degraded', degraded: true, degraded_reason: 'source_failure', duration_ms: 1200, source_count: 0 }) })
    const turn = store.turns[TURN_ID_FAST]!
    await vi.waitFor(() => expect(turn.status).toBe('degraded'))
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(false)
    expect(turn.errorCode).toBe('403002') // 对账回填保持温和卡判定
    // fast 轮 done 后保活窗口照旧（既有终态逻辑未被拒答标记破坏）
    expect(es.closedByClient).toBe(false)
    expect(store.sseState).toBe('idle') // held → idle 映射
  })
})

describe('threadListStore 联装说明', () => {
  it('§4 第二行的 store 级联装断言归 unit/thread-list-store.test.ts（唯一出口 mock 全量）', () => {
    // 本文件聚焦 SSE 管线联装；threadListStore 的 REST/推荐池通道已在 unit 层全覆盖
    expect(true).toBe(true)
  })
})

describe('B22 HITL 审批序列（api.md §7.4 带审批形态 v1.37：transport 全链路 + 刷新恢复直驱）', () => {
  it('阶段 1 → 弹窗挂起（awaiting + pending 全量 + 生成中保留 + 等待期连接保持）；裁决提交 → 阶段 2 续流 → done 对账（rewrittenQueries/awaiting_ms/approved 形态 2.5 权威捕获）', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_AWAITING, status: 'running' })
    const store = useTurnStore()
    await store.ask('KB 里怎么融合检索？', 'fast')

    // 阶段 1：rewrite → approval_requested → awaiting 挂起（弹层状态派生数据面就位）
    const es = MockEventSource.instances[0]!
    expect(es.url).toContain(`/api/v1/turns/${TURN_ID_AWAITING}/events`)
    es.open()
    for (const f of toFrames(approvalRequestedSequence)) es.dispatch(f)
    const turn = store.turns[TURN_ID_AWAITING]!
    expect(turn.status).toBe('awaiting_approval')
    expect(turn.approval?.status).toBe('pending')
    expect(turn.approvalPreviews?.length).toBe(2) // 预览缓存捕获（弹层数据面）
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true) // awaiting 计入生成中（侧栏指示器不消失）
    expect(es.closedByClient).toBe(false) // 等待期连接保持（不 close 不重连——生命周期 15）

    // 裁决提交（POST §2.13 → 本地立即 running 不等 SSE）→ 阶段 2 续流经同一订阅到达
    mockedPost.mockResolvedValueOnce({ turn_id: TURN_ID_AWAITING, status: 'running', choice: 'kb_only' })
    await store.decideApproval(TURN_ID_AWAITING, 'kb_only')
    expect(turn.status).toBe('running')
    mockedGet.mockResolvedValueOnce({ ...turnDetailFastApproved, status: 'completed', duration_ms: 20000 })
    for (const f of toFrames(approvalResumeSequence)) es.dispatch(f)
    await vi.waitFor(() => {
      expect(store.turns[TURN_ID_AWAITING]!.approval?.status).toBe('approved') // done 对账 2.5 权威
    })
    // 2.5 权威捕获（刷新恢复/回看数据面）：rewritten_queries 顶层 + awaiting_ms + approved 形态
    expect(store.turns[TURN_ID_AWAITING]!.rewrittenQueries).toEqual(['KB 融合检索怎么做？', 'RRF 融合权重怎么设？'])
    expect(store.turns[TURN_ID_AWAITING]!.awaitingMs).toBe(9200)
    expect(store.turns[TURN_ID_AWAITING]!.approval).toEqual({ status: 'approved', choice: 'kb_only', note: '回答时优先引用知识库的 ADR-017 结论', decided_by: 'user' })
  })

  it('刷新恢复（reconcile 直驱——loadThread 逐轮对账同款入口）：2.5 approval=pending 全量 → 弹层重开形态投影 + awaiting_ms/rewrittenQueries 捕获 + awaiting 计入生成中', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID_AWAITING, status: 'running' })
    const store = useTurnStore()
    await store.ask('KB 里怎么融合检索？', 'fast')
    mockedGet.mockResolvedValueOnce(turnDetailFastAwaiting)
    await store.reconcile(TURN_ID_AWAITING)
    const turn = store.turns[TURN_ID_AWAITING]!
    expect(turn.status).toBe('awaiting_approval')
    expect(turn.approval).toEqual({ status: 'pending', verdict: 'has_hit', expires_at: '2026-11-01T08:14:06Z', previews: [...approvalPreviewFixtures] })
    expect(turn.approvalPreviews).toEqual([...approvalPreviewFixtures]) // 弹层重开数据面（previews 全量在 payload）
    expect(turn.awaitingMs).toBe(9200) // awaiting_ms 非零携带 → 投影
    expect(turn.rewrittenQueries).toEqual(['KB 融合检索怎么做？', 'RRF 融合权重怎么设？']) // 2.5 顶层权威源
    expect(store.generatingThreadIds.has(THREAD_ID)).toBe(true) // awaiting 计入生成中（刷新恢复侧栏指示器不消失）
  })
})
