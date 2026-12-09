/**
 * test/integration/kb-image-turn.test.ts — SSE images 事件 → turnStore 投影 → TurnBlock 图片区
 * 联装（KB 图片管线批 4；frontend-api.md §3 派发表 images 行 v1.54 + §5 ImageCardRow 行）。
 *
 * 链路：store.ask 建轮（REST mock）→ applyEvent（store 唯一事件入口）派发 §7.2 images 帧
 * （origin:"kb" + 缺省 web 混合条目 + 同轮 sources KB 来源）→ 断言投影逐条保真（origin/ref_no
 * 不丢失）→ TurnBlock 渲染二分支（KB=button 锚点 / web=a 外链）。
 * 缺省回归（integration 级）：全 web 条目（origin 缺省）渲染形态零变更——仅 a.img-card。
 */
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { apiGet, apiPost } from '@/api/client'
import { i18n } from '@/i18n'
import { peekTurnStream, subscribeTurn } from '@/sse/turnStream'
import type { TurnStreamController } from '@/sse/turnStream'
import TurnBlock from '@/components/answer/TurnBlock.vue'
import { useTurnStore } from '@/stores/turn'
import type { Source, TurnDetail } from '@/types/api'

const THREAD_ID = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'
const TURN_ID = 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b'

vi.mock('@/api/client', () => ({
  API_BASE_URL: '',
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
const mockedGet = vi.mocked(apiGet)
const mockedSubscribe = vi.mocked(subscribeTurn)
const mockedPeek = vi.mocked(peekTurnStream)

function fakeController(): TurnStreamController {
  return { turnId: TURN_ID, state: 'connecting', closed: false, close: vi.fn() }
}

const KB_SOURCE: Source = {
  source_id: 'f00d0002-0000-4000-8000-000000000002',
  ref_no: 1,
  source_type: 'kb',
  title: '系统架构手册.pdf',
  url: null,
  snippet: '架构示意 caption 命中……',
  score: 0.9,
  snapshot_available: false,
  kb_doc_id: '9a770001-0000-4000-8000-000000000002',
  kb_chunk_id: '5c2e0001-0000-4000-8000-000000000001',
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  sessionStorage.clear()
  vi.clearAllMocks()
  mockedSubscribe.mockImplementation(() => fakeController())
  mockedPeek.mockReturnValue(undefined)
})

async function seedRunningTurn(): Promise<ReturnType<typeof useTurnStore>> {
  mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
  const store = useTurnStore()
  await store.ask('看看这张架构图', 'fast')
  return store
}

describe('integration — SSE images 帧 → store → 图片区（origin 二分）', () => {
  it('images 帧（kb+web 混合）投影逐条保真（origin/ref_no 不丢），TurnBlock 二分支渲染', async () => {
    const store = await seedRunningTurn()
    store.applyEvent(TURN_ID, {
      id: 10,
      event: 'images',
      data: {
        seq: 10,
        turn_id: TURN_ID,
        ts: '2026-12-09T00:00:00Z',
        images: [
          { url: 'https://example.com/web.png', source_url: 'https://example.com/p', title: '网页图' },
          { url: '/api/v1/kb/images/b2c3d4e5-0000-4000-8000-000000000003', origin: 'kb', ref_no: 1, title: '架构图' },
        ],
      },
    })
    const turn = store.turns[TURN_ID]!
    expect(turn.images).toHaveLength(2)
    expect(turn.images[1]).toMatchObject({ origin: 'kb', ref_no: 1 })

    const w = mount(TurnBlock, { props: { turn }, global: { plugins: [i18n] } })
    expect(w.findAll('a.img-card')).toHaveLength(1)
    expect(w.findAll('button.img-card')).toHaveLength(1)
    expect(w.find('[data-kb-image="1"]').exists()).toBe(true)
  })

  it('同轮 sources 帧（KB 来源）+ images 帧（ref_no=1）→ 锚点与来源共存（联动数据面齐备）', async () => {
    const store = await seedRunningTurn()
    store.applyEvent(TURN_ID, {
      id: 9,
      event: 'sources',
      data: { seq: 9, turn_id: TURN_ID, ts: '2026-12-09T00:00:00Z', batch: [KB_SOURCE], total: 1 },
    })
    store.applyEvent(TURN_ID, {
      id: 10,
      event: 'images',
      data: {
        seq: 10,
        turn_id: TURN_ID,
        ts: '2026-12-09T00:00:00Z',
        images: [{ url: '/api/v1/kb/images/b2c3d4e5-0000-4000-8000-000000000003', origin: 'kb', ref_no: 1 }],
      },
    })
    const turn = store.turns[TURN_ID]!
    expect(turn.sources).toHaveLength(1)
    expect(turn.sources[0]!.source_type).toBe('kb')

    const w = mount(TurnBlock, { props: { turn }, global: { plugins: [i18n] } })
    expect(w.find('[data-kb-image="1"]').exists()).toBe(true)
    expect(w.find('button.img-card').exists()).toBe(true)
  })

  it('缺省回归（integration 级）：全 web 条目（origin 缺省）→ 仅既有 a.img-card 形态（零 button/锚点）', async () => {
    const store = await seedRunningTurn()
    store.applyEvent(TURN_ID, {
      id: 10,
      event: 'images',
      data: {
        seq: 10,
        turn_id: TURN_ID,
        ts: '2026-12-09T00:00:00Z',
        images: [
          { url: 'https://example.com/a.png' },
          { url: 'https://example.com/b.png', title: '带标题图' },
        ],
      },
    })
    const turn = store.turns[TURN_ID]!
    expect(turn.images).toHaveLength(2)
    expect(turn.images.some((i) => i.origin === 'kb')).toBe(false)

    const w = mount(TurnBlock, { props: { turn }, global: { plugins: [i18n] } })
    expect(w.findAll('a.img-card')).toHaveLength(2)
    expect(w.find('button.img-card').exists()).toBe(false)
    expect(w.find('[data-kb-image]').exists()).toBe(false)
    expect(w.find('[data-testid="kb-image-failed"]').exists()).toBe(false)
  })

  it('回看一致面（plan §5 批 4：回看/刷新恢复/重放下 KB 图一致）——2.5 reconcile 投影 origin/ref_no 保真', async () => {
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
    const store = useTurnStore()
    await store.ask('回看一致', 'fast')
    const detail: TurnDetail = {
      turn_id: TURN_ID,
      thread_id: THREAD_ID,
      mode: 'fast',
      status: 'completed',
      query: '回看一致',
      query_lang: 'zh',
      rewritten_queries: [],
      parent_turn_id: null,
      answer_md: '答案',
      sources: [KB_SOURCE],
      images: [
        { url: 'https://example.com/web.png' },
        { url: '/api/v1/kb/images/b2c3d4e5-0000-4000-8000-000000000003', origin: 'kb', ref_no: 1, title: '架构图' },
      ],
      stages: [],
      degraded: false,
      degraded_reason: null,
      error: null,
      usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, cost_usd: 0 },
      duration_ms: 1200,
      export_available: false,
      created_at: '2026-12-09T00:00:00Z',
      finished_at: null,
      incognito: false,
      cancel_reason: null,
      followups: null,
    }
    mockedGet.mockResolvedValueOnce(detail)
    await store.reconcile(TURN_ID)
    const turn = store.turns[TURN_ID]!
    expect(turn.images[1]).toMatchObject({ origin: 'kb', ref_no: 1 })

    const w = mount(TurnBlock, { props: { turn }, global: { plugins: [i18n] } })
    expect(w.find('button.img-card').exists()).toBe(true)
    expect(w.find('[data-kb-image="1"]').exists()).toBe(true)
  })
})
