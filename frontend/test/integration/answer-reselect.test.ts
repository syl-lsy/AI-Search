/**
 * test/integration/answer-reselect.test.ts — HITL 手动重选全链路集成（v1.46 增；ask 审计定案
 * 约束⑤ integration 面：回看入口 → 复用弹层重选模式 → 提交 → followUp 带 override → 新轮
 * subscribe）。
 *
 * 联装形态：AnswerView 真身（App + router）+ turnStore/turnStream 真身 + MockEventSource +
 * REST mock（harness 同 direct-turn.test.ts 手法）。断言链：
 *   1. approved 轮回看折叠条渲染「重新选择」入口；
 *   2. 点击入口 → 复用 ApprovalSheet 重弹（mode=reselect：标题=重新选择检索范围）；
 *   3. 选「仅知识库」→ POST /api/v1/threads/{threadId}/turns 体含 query（源轮 question）/
 *      mode/hitl_scope_override/hitl_reselect_of（零 /approval 调用——同轮决定语义不复用）；
 *   4. 新轮种子化 + SSE 订阅建立（MockEventSource 实例）+ 轮块追加渲染 + 弹层随 submitted 关闭。
 */
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import { apiGet, apiPost } from '@/api/client'
import App from '@/App.vue'
import { i18n } from '@/i18n'
import { modelsFixture } from '@/mocks/models'
import { THREAD_ID_FAST, TURN_ID_AWAITING, turnDetailFastCompleted } from '@/mocks/turnDetails'
import { threadListFixture } from '@/mocks/threads'
import { router } from '@/router'
import type { TurnDetail } from '@/types/api'

import { MockEventSource } from '../helpers/mockEventSource'

const THREAD_ID = THREAD_ID_FAST
const SOURCE_TURN_ID = TURN_ID_AWAITING
const NEW_TURN_ID = 'd31b9d74-2a41-4f6e-b3c2-5d6e7f809a2c'

vi.mock('@/api/client', () => ({
  API_BASE_URL: '',
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  apiPut: vi.fn(),
  apiPatch: vi.fn(),
  apiDelete: vi.fn(),
  apiDownload: vi.fn(),
  normalizeError: () => ({ name: 'ApiError', code: 'network_error', message: '网络异常，请稍后重试' }),
}))

const mockedGet = vi.mocked(apiGet)
const mockedPost = vi.mocked(apiPost)

/** 已裁决回看态源轮（2.5 approved 形态——REST 无 previews 键，弹层重选预览区走降级文案） */
const approvedDetail: TurnDetail = {
  ...turnDetailFastCompleted,
  turn_id: SOURCE_TURN_ID,
  query: 'KB 里怎么融合检索？',
  status: 'completed',
  approval: { status: 'approved', choice: 'kb_only', note: '优先引用 ADR-017 结论', decided_by: 'user' },
  awaiting_ms: 9200,
}

let wrapper: VueWrapper | null = null

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  sessionStorage.clear()
  vi.clearAllMocks()
  MockEventSource.reset()
  vi.stubGlobal('EventSource', MockEventSource)
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => setTimeout(() => cb(0), 16))
  i18n.global.locale.value = 'zh-CN'
})

afterEach(async () => {
  wrapper?.unmount()
  wrapper = null
  await nextTick()
  vi.unstubAllGlobals()
})

async function mountOnApprovedThread(): Promise<VueWrapper> {
  mockedGet.mockImplementation(async (url: string) => {
    if (url === '/api/v1/threads') return threadListFixture
    if (url === '/api/v1/models') return modelsFixture
    if (url === `/api/v1/threads/${THREAD_ID}`) {
      return {
        thread_id: THREAD_ID,
        title: '重选链路集成夹具线程',
        mode_summary: 'fast',
        turn_count: 1,
        has_artifacts: false,
        created_at: '2026-11-01T08:15:00Z',
        updated_at: '2026-11-01T08:15:02Z',
        turns: [
          {
            turn_id: SOURCE_TURN_ID,
            mode: 'fast',
            status: 'completed',
            query: approvedDetail.query,
            query_lang: 'zh',
            has_report: false,
            degraded: false,
            duration_ms: approvedDetail.duration_ms,
            created_at: '2026-11-01T08:15:00Z',
          },
        ],
      }
    }
    if (url === `/api/v1/turns/${SOURCE_TURN_ID}`) return approvedDetail
    throw new Error(`unexpected GET ${url}`)
  })

  await router.push('/')
  await router.isReady()
  wrapper = mount(App, { global: { plugins: [createPinia(), router, i18n] } })
  await router.push(`/thread/${THREAD_ID}`)
  await flushPromises()
  await nextTick()
  return wrapper
}

describe('HITL 手动重选全链路（回看入口 → 弹层 → 提交 → followUp override → 新轮 subscribe）', () => {
  it('入口点击重弹重选层；选「仅知识库」→ 追问 POST 携带 override + 新轮订阅 + 轮块追加 + 弹层关闭', async () => {
    const w = await mountOnApprovedThread()

    // ① 回看折叠条 + 重选入口（approved 形态）——AnswerView 非 Teleport 面（wrapper 查询；
    //    mount(App) 默认 detached 挂载，仅弹层 Teleport 到 body 才可 document 查询）
    const entry = w.find('[data-testid="approval-recall-reselect"]')
    expect(entry.exists()).toBe(true)

    // ② 点击入口 → 复用 ApprovalSheet 重弹（mode=reselect，Teleport body——document 查询）
    await entry.trigger('click')
    await flushPromises()
    const panel = document.querySelector('[data-testid="hitl-sheet"]')
    expect(panel).not.toBeNull()
    expect(panel!.getAttribute('aria-label')).toBe('重新选择检索范围')
    expect(document.querySelector('[data-testid="approval-reselect-preview-empty"]')).not.toBeNull() // 刷新场景降级文案（REST 无 previews）

    // ③ 选「仅知识库」→ 同 query 追问 POST 携带 override（零 /approval 调用）
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: NEW_TURN_ID, status: 'running' })
    document.querySelector<HTMLButtonElement>('[data-testid="approval-choice-kb_only"]')!.click()
    await flushPromises()
    expect(mockedPost).toHaveBeenCalledTimes(1)
    expect(mockedPost).toHaveBeenCalledWith(`/api/v1/threads/${THREAD_ID}/turns`, {
      query: 'KB 里怎么融合检索？',
      mode: 'fast',
      hitl_scope_override: 'kb_only',
      hitl_reselect_of: SOURCE_TURN_ID,
    })
    expect(mockedPost).not.toHaveBeenCalledWith(`/api/v1/turns/${SOURCE_TURN_ID}/approval`, expect.anything())

    // ④ 新轮 SSE 订阅建立（MockEventSource 实例——普通新轮渲染链路）+ 轮块追加 + 弹层关闭
    expect(MockEventSource.instances.some((i) => i.url === `/api/v1/turns/${NEW_TURN_ID}/events`)).toBe(true)
    expect(w.findAll('[data-testid="turn-block"]').length).toBe(2)
    expect(document.querySelector('[data-testid="hitl-sheet"]')).toBeNull()
    w.unmount()
  })
})
