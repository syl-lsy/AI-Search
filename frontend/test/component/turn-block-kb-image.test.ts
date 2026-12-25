/**
 * test/component/turn-block-kb-image.test.ts — TurnBlock KB 图接线（KB 图片管线批 4）。
 *
 * 契约口径（frontend-api.md §3 images 行 v1.54 ②③；§5 ImageCardRow 行 v1.54）：
 *   - 点击 KB 图 = ① 定位高亮该轮来源卡（沿既有 cite 链：emit('cite', turnId, ref_no)）+
 *     ② 打开该来源卡溯源下钻（emit('kb-image-open', source_id)——AnswerView 承接 onKbChunk）；
 *   - ref_no 解析不到 KB 来源（防御：web 同号/缺 kb_chunk_id）→ 仅定位、不下钻；
 *   - ref_no 缺席（§8.9）→ 点击 no-op（无锚点语义）；
 *   - 轮容器锚点 data-turn-id = onCite 反向高亮图片的作用域键（同轮 ref_no 从 1 起、跨轮同号）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import TurnBlock from '@/components/answer/TurnBlock.vue'
import { i18n } from '@/i18n'
import type { Source } from '@/types/api'
import type { TurnState } from '@/stores/turn'

vi.mock('@/composables/toast', () => ({ toast: vi.fn() }))

const TURN_ID = 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b'
const KB_SOURCE_ID = 'f00d0002-0000-4000-8000-000000000002'
const KB_DOC_ID = '9a770001-0000-4000-8000-000000000002'
const KB_URL = '/api/v1/kb/images/b2c3d4e5-0000-4000-8000-000000000003'

const KB_SOURCE: Source = {
  source_id: KB_SOURCE_ID,
  ref_no: 1,
  source_type: 'kb',
  title: '系统架构手册.pdf',
  url: null,
  snippet: '架构示意 caption 命中……',
  score: 0.9,
  snapshot_available: false,
  kb_doc_id: KB_DOC_ID,
  kb_chunk_id: '5c2e0001-0000-4000-8000-000000000001',
}

function makeTurn(partial: Partial<TurnState>): TurnState {
  return {
    turnId: TURN_ID,
    threadId: '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f',
    mode: 'fast',
    question: '测试问题',
    status: 'completed',
    answer_md: '',
    thinkingByStage: {},
    segSeq: {},
    runningSeg: null,
    sources: [],
    images: [],
    stages: [],
    memory_hits: null,
    compactSeq: 0,
    compactAt: null,
    incognito: false,
    cancelReason: null,
    followups: null,
    feedbackHelpful: null,
    lastSeq: 9,
    errorMsg: null,
    errorCode: null,
    refusalPendingClose: false,
    degradedReason: null,
    memorySaved: null,
    durationMs: null,
    exportAvailable: false,
    approval: null,
    approvalPreviews: null,
    awaitingMs: null,
    rewrittenQueries: null,
    fileGenState: 'idle',
    generatedFiles: [],
    fileGenActive: false,
    ...partial,
  }
}

function mountTurn(turn: TurnState) {
  return mount(TurnBlock, { props: { turn }, global: { plugins: [i18n] } })
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('TurnBlock — KB 图接线（§3 images 行 v1.54 ②③）', () => {
  it('轮容器锚点 data-turn-id = turnId（反向高亮组作用域键）', () => {
    const w = mountTurn(makeTurn({}))
    expect(w.find('article.turn-block').attributes('data-turn-id')).toBe(TURN_ID)
  })

  it('点击 KB 图（ref_no→KB 来源）→ emit cite(turnId, ref_no) + kb-image-open(source_id)', async () => {
    const w = mountTurn(
      makeTurn({
        sources: [KB_SOURCE],
        images: [{ url: KB_URL, origin: 'kb', ref_no: 1, title: '架构图' }],
      }),
    )
    await w.find('button.img-card').trigger('click')
    expect(w.emitted('cite')).toEqual([[TURN_ID, 1]])
    expect(w.emitted('kb-image-open')).toEqual([[KB_SOURCE_ID]])
  })

  it('ref_no 解析为 web 来源（防御）→ 仅 emit cite 定位，不 emit kb-image-open', async () => {
    const webSource: Source = { ...KB_SOURCE, source_id: 'aaaa0001-0000-4000-8000-000000000009', source_type: 'web', kb_doc_id: null, kb_chunk_id: null }
    const w = mountTurn(
      makeTurn({
        sources: [webSource],
        images: [{ url: KB_URL, origin: 'kb', ref_no: 1 }],
      }),
    )
    await w.find('button.img-card').trigger('click')
    expect(w.emitted('cite')).toEqual([[TURN_ID, 1]])
    expect(w.emitted('kb-image-open')).toBeUndefined()
  })

  it('ref_no 指向的 KB 来源缺 kb_chunk_id（防御）→ 不 emit kb-image-open', async () => {
    const noChunk: Source = { ...KB_SOURCE, kb_chunk_id: null }
    const w = mountTurn(
      makeTurn({
        sources: [noChunk],
        images: [{ url: KB_URL, origin: 'kb', ref_no: 1 }],
      }),
    )
    await w.find('button.img-card').trigger('click')
    expect(w.emitted('cite')).toEqual([[TURN_ID, 1]])
    expect(w.emitted('kb-image-open')).toBeUndefined()
  })

  it('ref_no 缺席（§8.9）→ 点击 no-op（无 cite、无 kb-image-open）', async () => {
    const w = mountTurn(
      makeTurn({
        sources: [KB_SOURCE],
        images: [{ url: KB_URL, origin: 'kb' }],
      }),
    )
    await w.find('button.img-card').trigger('click')
    expect(w.emitted('cite')).toBeUndefined()
    expect(w.emitted('kb-image-open')).toBeUndefined()
  })

  it('origin 缺省（web 图）→ 点击行为与 KB 链路无关（web 卡走既有外链，不 emit kb-image-open）', async () => {
    const w = mountTurn(
      makeTurn({
        sources: [KB_SOURCE],
        images: [{ url: 'https://example.com/web.png', source_url: 'https://example.com/p' }],
      }),
    )
    const anchor = w.find('a.img-card')
    expect(anchor.exists()).toBe(true)
    await anchor.trigger('click')
    expect(w.emitted('kb-image-open')).toBeUndefined()
  })
})
