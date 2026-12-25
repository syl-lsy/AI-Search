/**
 * test/integration/artifact-view.test.ts — AnswerView × artifactStore 视图编排联装（REQ-024/A11，
 * api.md §5.2 消费面；frontend-api.md §5 ArtifactPanel 行「数据面归视图编排」）。
 *
 * 覆盖（三层接缝面——store 门控/守卫语义归 artifact-store.test.ts，组件渲染面归
 * artifact-panel.test.ts，本件只压「2.3 就位 → 门控拉取 → 终态刷新」的视图编排）：
 *   - ① 纯 fast 线程（2.3 has_artifacts=false）→ 零产物请求 + 零产物区块（A11 第二条 GWT 全链）；
 *   - ② has_artifacts=true → loadThread 经 syncThread 门控拉取 §5.2 → 面板行渲染；
 *   - ③ done 终态刷新编排：SSE done → 轮「running→completed」跨越 → refreshOnTurnSettled
 *     追加拉取恰一次（挂载即终态的历史轮不重复刷——syncThread 首拉已覆盖）。
 *
 * 联装形态沿 test/component/answer-view-route.test.ts 同族（真实 router + i18n 单例 + 独立
 * pinia + App 挂载 + apiGet dispatcher fixture 驱动、意外 URL 恒 throw + MockEventSource 替身）。
 */
import { createPinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { apiGet } from '@/api/client'
import App from '@/App.vue'
import { i18n } from '@/i18n'
import { modelsFixture } from '@/mocks/models'
import { THREAD_ID_FAST, TURN_ID_FAST, turnDetailFastCompleted } from '@/mocks/turnDetails'
import { fastSequence } from '@/mocks/sseSequences'
import { threadListFixture } from '@/mocks/threads'
import { router } from '@/router'
import { useArtifactStore } from '@/stores/artifact'
import type { ArtifactListItem } from '@/types/api'

import { MockEventSource } from '../helpers/mockEventSource'

/** jsdom 无 scrollIntoView：来源面板跟随 watch（flush:post）会在滚动类测试的晚到 rAF 里触发定位——文件级补桩（浏览器恒有该 API） */
if (typeof Element.prototype.scrollIntoView !== 'function') {
  Element.prototype.scrollIntoView = () => {}
}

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

/** §5.2 条目构造（八键；形态同 artifact-store.test.ts） */
function artifact(partial: Partial<ArtifactListItem>): ArtifactListItem {
  return {
    artifact_id: 'b0af0001-0000-4000-8000-000000000001',
    artifact_type: 'report',
    filename: 'report_20261101_1614.md',
    size_bytes: 18342,
    content_type: 'text/markdown',
    turn_id: TURN_ID_FAST,
    created_at: '2026-11-01T08:14:40Z',
    download_path: `/api/v1/threads/${THREAD_ID_FAST}/artifacts/b0af0001-0000-4000-8000-000000000001/download`,
    ...partial,
  }
}

const listFixture = {
  total: 2,
  items: [
    artifact({}),
    artifact({
      artifact_id: '1f9e0002-0000-4000-8000-000000000002',
      artifact_type: 'code_output',
      filename: 'artifacts/trend.png',
      size_bytes: 45210,
      content_type: 'image/png',
      created_at: '2026-11-01T08:14:12Z',
      download_path: `/api/v1/threads/${THREAD_ID_FAST}/artifacts/1f9e0002-0000-4000-8000-000000000002/download`,
    }),
  ],
}

/** 2.3 线程骨架（单 fast 轮；has_artifacts 投影与轮状态可调） */
function threadDetail(hasArtifacts: boolean, status: 'completed' | 'running') {
  return {
    thread_id: THREAD_ID_FAST,
    title: 'LangGraph 的 Send API 和 Router 的区别？',
    mode_summary: 'fast' as const,
    turn_count: 1,
    has_artifacts: hasArtifacts,
    created_at: '2026-11-01T08:12:00Z',
    updated_at: '2026-11-01T09:40:11Z',
    turns: [
      {
        turn_id: TURN_ID_FAST,
        mode: 'fast' as const,
        status,
        query: turnDetailFastCompleted.query,
        query_lang: 'zh' as const,
        has_report: false,
        degraded: false,
        duration_ms: status === 'running' ? 0 : 7_420,
        created_at: '2026-11-01T08:12:00Z',
      },
    ],
  }
}

/** dispatcher：models/threads/2.3/2.5/§5.2 五资源；artifacts 拉取计数与 2.5 翻转外泄（编排断言面） */
function installDispatcher(opts: { hasArtifacts: boolean; turnStatus: 'completed' | 'running' }) {
  let artifactsCalls = 0
  let turnServed =
    opts.turnStatus === 'running'
      ? { ...turnDetailFastCompleted, status: 'running' as const, answer_md: '', sources: [], images: [], duration_ms: 0 }
      : turnDetailFastCompleted
  mockedGet.mockImplementation(async (url: string) => {
    if (url === '/api/v1/models') return modelsFixture
    if (url === '/api/v1/threads') return threadListFixture
    if (url === `/api/v1/threads/${THREAD_ID_FAST}`) return threadDetail(opts.hasArtifacts, opts.turnStatus)
    if (url === `/api/v1/turns/${TURN_ID_FAST}`) return turnServed
    if (url === `/api/v1/threads/${THREAD_ID_FAST}/artifacts`) {
      artifactsCalls += 1
      // apiGet mock = 信封解包后的数据层（answer-view-route 同形态——裸 fixture；
      // 信封形态归 artifact-store.test.ts 的 adapter 层）
      return listFixture
    }
    throw new Error(`unexpected GET ${url}`)
  })
  return {
    /** §5.2 端点被视图编排请求的次数（首拉/刷新计数） */
    get artifactsCalls(): number {
      return artifactsCalls
    },
    /** 2.5 权威翻转至终态形态（done 后对账读到完成态——服务端先落库后发 done 的时序投影） */
    settleTurn(): void {
      turnServed = turnDetailFastCompleted
    },
  }
}

let wrapper: VueWrapper | null = null

beforeEach(async () => {
  localStorage.clear()
  sessionStorage.clear()
  vi.clearAllMocks()
  i18n.global.locale.value = 'zh-CN'
  MockEventSource.reset()
  vi.stubGlobal('EventSource', MockEventSource)
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => setTimeout(() => cb(0), 16))
  await router.push('/')
  await router.isReady()
})

afterEach(async () => {
  wrapper?.unmount()
  wrapper = null
  await flushPromises()
  vi.unstubAllGlobals()
})

describe('AnswerView × artifactStore 视图编排（REQ-024/A11）', () => {
  it('纯 fast 线程（2.3 has_artifacts=false）→ 零产物请求 + 零产物区块（A11 第二条 GWT 全链）', async () => {
    const dispatcher = installDispatcher({ hasArtifacts: false, turnStatus: 'completed' })
    const pinia = createPinia()
    wrapper = mount(App, { global: { plugins: [pinia, router, i18n] } })
    await router.push(`/thread/${THREAD_ID_FAST}`)
    await flushPromises()

    // 门控未过：零请求（A11 前半——拉取不发生）+ 零渲染（A11 后半——非空壳）
    expect(dispatcher.artifactsCalls).toBe(0)
    expect(useArtifactStore(pinia).hasArtifacts).toBe(false)
    expect(wrapper.find('[data-testid="artifact-panel"]').exists()).toBe(false)
  })

  it('has_artifacts=true → loadThread 经 syncThread 门控拉取 §5.2 → 产物面板行渲染', async () => {
    const dispatcher = installDispatcher({ hasArtifacts: true, turnStatus: 'completed' })
    const pinia = createPinia()
    wrapper = mount(App, { global: { plugins: [pinia, router, i18n] } })
    await router.push(`/thread/${THREAD_ID_FAST}`)
    await flushPromises()

    // 门控拉取恰一次（2.3 就位 → syncThread 首拉；终态轮零订阅——纯 REST 面）
    expect(dispatcher.artifactsCalls).toBe(1)
    const store = useArtifactStore(pinia)
    expect(store.hasArtifacts).toBe(true)
    expect(store.items).toHaveLength(2)
    expect(store.loaded).toBe(true)
    // 面板随 store 落位渲染（行渲染细节归 component 层 artifact-panel.test.ts）
    expect(wrapper.find('[data-testid="artifact-panel"]').exists()).toBe(true)
    expect(wrapper.findAll('[data-testid="artifact-row"]')).toHaveLength(2)
  })

  it('done 终态刷新编排：SSE done → 轮「running→completed」跨越 → refreshOnTurnSettled 追加拉取恰一次', async () => {
    const dispatcher = installDispatcher({ hasArtifacts: true, turnStatus: 'running' })
    const pinia = createPinia()
    wrapper = mount(App, { global: { plugins: [pinia, router, i18n] } })
    await router.push(`/thread/${THREAD_ID_FAST}`)
    await flushPromises()

    // 初始：syncThread 首拉恰一次；running 轮订阅在位（done 帧的承载连接）
    expect(dispatcher.artifactsCalls).toBe(1)
    const es = MockEventSource.instances.find((i) => i.url.includes(TURN_ID_FAST))
    expect(es).toBeDefined()

    // done 帧（fastSequence 终帧）→ 轮终态跨越；2.5 对账随权威翻转（settleTurn 切终态形态）
    const doneEvent = fastSequence.find((e) => e.event === 'done')
    expect(doneEvent).toBeDefined()
    dispatcher.settleTurn()
    es!.dispatch({ id: doneEvent!.id, type: doneEvent!.event, data: JSON.stringify(doneEvent!.data) })
    await flushPromises()

    // 终态跨越 → refreshOnTurnSettled 追加拉取恰一次（挂载期对账路径不触发——历史轮终态不重刷）
    expect(dispatcher.artifactsCalls).toBe(2)
    expect(useArtifactStore(pinia).loaded).toBe(true)
  })

  it('A63⑥ 门控翻转（M7 v1.56）：初始 has_artifacts=false 页内 file_gen 轮 done(artifacts) → markArtifactsLocally 本地翻转 → 面板页内出现（不等 ThreadDetail 重取）', async () => {
    const dispatcher = installDispatcher({ hasArtifacts: false, turnStatus: 'running' })
    const pinia = createPinia()
    wrapper = mount(App, { global: { plugins: [pinia, router, i18n] } })
    await router.push(`/thread/${THREAD_ID_FAST}`)
    await flushPromises()

    // 初始：2.3 投影 false → 门控未过零请求零渲染（A11 基线形态）
    expect(dispatcher.artifactsCalls).toBe(0)
    const store = useArtifactStore(pinia)
    expect(store.hasArtifacts).toBe(false)
    expect(wrapper.find('[data-testid="artifact-panel"]').exists()).toBe(false)

    // 页内 file_gen 轮终态：done 帧携带 artifacts（SseDoneEvent v1.63 可选键，seq 越过既有帧）
    const baseDone = fastSequence.find((e) => e.event === 'done')
    expect(baseDone).toBeDefined()
    const es = MockEventSource.instances.find((i) => i.url.includes(TURN_ID_FAST))
    expect(es).toBeDefined()
    const doneSeq = Number(baseDone!.id) + 20
    dispatcher.settleTurn()
    es!.dispatch({
      id: doneSeq,
      type: 'done',
      data: JSON.stringify({
        ...baseDone!.data,
        seq: doneSeq,
        artifacts: [
          {
            artifact_id: 'b0af0003-0000-4000-8000-000000000003',
            artifact_type: 'file_gen',
            filename: '环境配置指南.pdf',
            content_type: 'application/pdf',
            size_bytes: 1200,
          },
        ],
      }),
    })
    await flushPromises()

    // 本地翻转（不等 ThreadDetail 重取）→ 翻转触发 load → 面板页内出现
    expect(store.hasArtifacts).toBe(true)
    expect(dispatcher.artifactsCalls).toBeGreaterThanOrEqual(1)
    expect(store.loaded).toBe(true)
    expect(wrapper.find('[data-testid="artifact-panel"]').exists()).toBe(true)
    // 面板只渲染 report/code_output（listFixture 两行；file_gen 条目归轮级 GeneratedFileZone）
    expect(wrapper.findAll('[data-testid="artifact-row"]')).toHaveLength(2)
  })
})
