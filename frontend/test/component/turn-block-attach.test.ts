/**
 * test/component/turn-block-attach.test.ts — TurnBlock 回看附图缩略条（M4 批次 3 REQ-025，
 * 规格 §5「回看渲染：答案区附图缩略条——url 相对路径拼 VITE_API_BASE_URL 出口同源；禁 v-html」）。
 *
 * 数据源 = turn.attachedImages（2.5 attached_images 四键投影，stores/turn.ts reconcile 回填；
 * 无图轮键省略投影 null → 整块不渲染）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { API_BASE_URL } from '@/api/client'
import TurnBlock from '@/components/answer/TurnBlock.vue'
import { i18n } from '@/i18n'
import type { TurnState } from '@/stores/turn'

vi.mock('@/composables/toast', () => ({
  toast: vi.fn(),
}))

beforeEach(() => {
  setActivePinia(createPinia())
})

function makeTurn(partial: Partial<TurnState>): TurnState {
  return {
    turnId: 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b',
    threadId: '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f',
    mode: 'fast',
    question: '测试问题',
    status: 'completed',
    answer_md: '答案',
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

const ATTACHED: NonNullable<TurnState['attachedImages']> = [
  {
    image_id: 'a1b2c3d4-0000-4000-8000-000000000001',
    url: '/api/v1/turns/c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b/images/a1b2c3d4-0000-4000-8000-000000000001',
    content_type: 'image/png',
    size_bytes: 12345,
  },
  {
    image_id: 'a1b2c3d4-0000-4000-8000-000000000002',
    url: '/api/v1/turns/c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b/images/a1b2c3d4-0000-4000-8000-000000000002',
    content_type: 'image/jpeg',
    size_bytes: 678,
  },
]

function mountTurn(turn: TurnState) {
  return mount(TurnBlock, {
    props: { turn },
    global: { plugins: [i18n] },
  })
}

describe('TurnBlock 回看附图缩略条（attached_images 投影）', () => {
  it('attachedImages 两张：逐张渲染 img，src=API_BASE_URL+相对路径（数组序=position 升序）', () => {
    const w = mountTurn(makeTurn({ attachedImages: ATTACHED }))
    const strip = w.find('[data-testid="attached-images"]')
    expect(strip.exists()).toBe(true)
    const imgs = strip.findAll('img')
    expect(imgs).toHaveLength(2)
    expect(imgs[0]!.attributes('src')).toBe(`${API_BASE_URL}${ATTACHED[0]!.url}`)
    expect(imgs[1]!.attributes('src')).toBe(`${API_BASE_URL}${ATTACHED[1]!.url}`)
    // 禁 v-html 纪律：缩略条内只允许 img 元素（纯属性插值，无 HTML 注入面）
    expect(strip.element.querySelectorAll('*')).toHaveLength(2)
  })

  it('无图轮（attachedImages=null）：缩略条整块不渲染', () => {
    const w = mountTurn(makeTurn({}))
    expect(w.find('[data-testid="attached-images"]').exists()).toBe(false)
  })

  it('空数组：缩略条不渲染（无空区块原则）', () => {
    const w = mountTurn(makeTurn({ attachedImages: [] }))
    expect(w.find('[data-testid="attached-images"]').exists()).toBe(false)
  })
})
