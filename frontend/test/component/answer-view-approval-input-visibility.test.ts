/**
 * test/component/answer-view-approval-input-visibility.test.ts — HITL 弹层开启期间追问卡隐藏
 * （frontend-api.md §5 ApprovalSheet 行 v1.55：弹出期间 SearchCard 不渲染、弹层占据输入区，
 * 关闭后恢复——恢复原始设计原型形态）。
 *
 * 断言面（§1 AnswerView 行 / §3 生命周期 15）：
 *   - 弹层开启：SearchCard（data-testid=follow-bar）不渲染 + .fab-above-input 同步隐藏 +
 *     .follow-card-host 以弹层开启前实测高度 min-height 占位（HitlSheet measureAnchor 以
 *     .follow-bar top 为 sheet 顶沿——宿主塌陷会让 sheet 变矮、原输入区露出下层内容）。
 *   - 弹层关闭：SearchCard 恢复渲染；**关闭后焦点返还追问卡 textarea**（v1.55 修复轮 P2-1——
 *     HitlSheet previouslyFocused 指向随 v-if 卸载的旧 textarea 时 focus 落空掉到 body，
 *     AnswerView 在他处未接管焦点时把焦点还给新追问卡）；**submit-btn 在位 + placeholder 非
 *     followDisabledHint**（原 answer-view-route 占线断言面恢复——占线判定 canStop 仍只认
 *     running|queued，awaiting/canceled 终态都是非占线形态）。
 * 两挂载形态：live 审批（取消路径收口 + 裁决路径收口）与 reselect 重选（× 非破坏性 dismiss）。
 *
 * 联装形态与 answer-view-route.test.ts 同族：真实 router + i18n 单例 + 独立 pinia + REST mock
 * （fixture 驱动）+ MockEventSource 替身。jsdom 无布局引擎：占位高度经
 * getBoundingClientRect 原型桩注入（height=148px）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { apiGet, apiPost } from '@/api/client'
import App from '@/App.vue'
import { i18n } from '@/i18n'
import { modelsFixture } from '@/mocks/models'
import {
  THREAD_ID_FAST,
  TURN_ID_AWAITING,
  turnDetailFastApproved,
  turnDetailFastAwaiting,
} from '@/mocks/turnDetails'
import { threadListFixture } from '@/mocks/threads'
import { router } from '@/router'

import { MockEventSource } from '../helpers/mockEventSource'

/** jsdom 无 scrollIntoView：来源面板跟随 watch（flush:post）触发定位——文件级补桩（浏览器恒有该 API） */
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
const mockedPost = vi.mocked(apiPost)

let wrapper: VueWrapper | null = null

/** approved 轮 completed 终态（回看折叠条常态——canStop=false 非占线，关闭后 submit-btn 在位断言面） */
const turnDetailFastApprovedCompleted: typeof turnDetailFastApproved = {
  ...turnDetailFastApproved,
  status: 'completed',
}

/** 审批门线程 2.3 骨架（status 复用——answer-view-route 同款 + completed 终态） */
function approvalThreadDetail(status: 'awaiting_approval' | 'running' | 'completed') {
  return {
    thread_id: THREAD_ID_FAST,
    title: '审批门线程',
    mode_summary: 'fast' as const,
    turn_count: 1,
    has_artifacts: false,
    created_at: '2026-11-01T08:12:00Z',
    updated_at: '2026-11-01T09:40:11Z',
    turns: [
      {
        turn_id: TURN_ID_AWAITING,
        mode: 'fast' as const,
        status,
        query: 'KB 里怎么融合检索？',
        query_lang: 'zh' as const,
        has_report: false,
        degraded: false,
        duration_ms: 0,
        created_at: '2026-11-01T08:12:00Z',
      },
    ],
  }
}

function installDispatcher(status: 'awaiting_approval' | 'running' | 'completed'): void {
  mockedGet.mockImplementation(async (url: string) => {
    if (url === '/api/v1/models') return modelsFixture
    if (url === '/api/v1/threads') return threadListFixture
    if (url === `/api/v1/threads/${THREAD_ID_FAST}`) return approvalThreadDetail(status)
    if (url === `/api/v1/turns/${TURN_ID_AWAITING}`) {
      if (status === 'awaiting_approval') return turnDetailFastAwaiting
      return status === 'running' ? turnDetailFastApproved : turnDetailFastApprovedCompleted
    }
    throw new Error(`unexpected GET ${url}`)
  })
}

/** 追问卡占位几何桩：宿主/卡片实测高度钉 148px（jsdom 无布局——getBoundingClientRect 恒零） */
function stubRectHeight(height: number): void {
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    return {
      x: 0,
      y: 0,
      top: 0,
      left: 0,
      right: 0,
      bottom: height,
      width: 0,
      height,
      toJSON: () => ({}),
    } as DOMRect
  })
}

beforeEach(async () => {
  setActivePinia(createPinia())
  localStorage.clear()
  sessionStorage.clear()
  vi.clearAllMocks()
  i18n.global.locale.value = 'zh-CN'
  MockEventSource.reset()
  vi.stubGlobal('EventSource', MockEventSource)
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => setTimeout(() => cb(0), 16))
  mockedPost.mockResolvedValue({})
  await router.push('/')
  await router.isReady()
})

afterEach(async () => {
  wrapper?.unmount()
  wrapper = null
  await flushPromises()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('AnswerView HITL 弹层开启期间追问卡隐藏（frontend-api v1.55：弹层占据输入区）', () => {
  it('live 审批·取消路径：弹层开启期间卡不渲染（fab 隐藏 + host 占位）；确认关闭后卡恢复 + submit-btn 在位 + 焦点返还 textarea', async () => {
    installDispatcher('awaiting_approval')
    stubRectHeight(148)
    // attachTo document.body：焦点返还断言需要真实文档树（VTU 缺省 detached——jsdom 对
    // isConnected=false 元素 focus() 无效；source-panel 焦点返还用例同款前置）
    wrapper = mount(App, { attachTo: document.body, global: { plugins: [createPinia(), router, i18n] } })
    await router.push(`/thread/${THREAD_ID_FAST}`)
    await flushPromises()

    // 前置：2.5 pending → 弹层开启（Teleport body 壳面板）；开启期间 SearchCard 不渲染
    expect(document.querySelector('[data-testid="hitl-sheet"]')).not.toBeNull()
    expect(wrapper!.find('[data-testid="follow-bar"]').exists()).toBe(false)
    // 联动面：fab-above-input 同步隐藏；host 以弹层开启前实测高度 min-height 占位（弹层锚点几何稳定）
    expect(wrapper!.find('.fab-above-input').exists()).toBe(false)
    expect(wrapper!.find('.follow-card-host').attributes('style')).toContain('min-height: 148px')
    // sse-note 保留（弹层覆盖整个 follow-bar，note 在弹层之下不影响视觉）
    expect(wrapper!.find('.sse-note').exists()).toBe(true)

    // 关闭入口①：× → 确认区 →「确认」→ canceled(user) 本地收口（首审 confirmClose=true 语义）
    const closeBtn = document.querySelector('[data-testid="hitl-close"]') as HTMLButtonElement | null
    expect(closeBtn).not.toBeNull()
    closeBtn!.click()
    await flushPromises()
    const confirmOk = document.querySelector('[data-testid="hitl-confirm-close"]') as HTMLButtonElement | null
    expect(confirmOk).not.toBeNull()
    confirmOk!.click()
    await flushPromises()

    expect(document.querySelector('[data-testid="hitl-sheet"]')).toBeNull()
    // 关闭后追问卡恢复渲染；占位随关闭移除（卡片自身高度接管）；fab 恢复
    expect(wrapper!.find('[data-testid="follow-bar"]').exists()).toBe(true)
    expect(wrapper!.find('.follow-card-host').attributes('style') ?? '').not.toContain('min-height')
    expect(wrapper!.find('.fab-above-input').exists()).toBe(true)
    // 占线判定面（原 answer-view-route 断言恢复，v1.55 关闭后口径）：canceled 终态非占线——
    // submit-btn 在位、placeholder 非 followDisabledHint（canStop 仍只认 running|queued）
    expect(wrapper!.find('[data-testid="follow-bar"] [data-testid="submit-btn"]').exists()).toBe(true)
    expect(wrapper!.find('[data-testid="follow-bar"] [data-testid="stop-btn"]').exists()).toBe(false)
    const textarea = wrapper!.find('[data-testid="follow-bar"] textarea')
    expect(textarea.attributes('placeholder')).toBe(i18n.global.t('answer.followPlaceholder'))
    expect(textarea.attributes('placeholder')).not.toBe(i18n.global.t('answer.followDisabledHint'))
    // 关闭后焦点返还（v1.55 修复轮 P2-1）：HitlSheet previouslyFocused 落空（旧卡随 v-if 卸载）
    // → AnswerView 在他处未接管焦点时把焦点还给新追问卡 textarea（键盘用户免重新点输入框）
    expect(document.activeElement).toBe(textarea.element)
  })

  it('live 审批·裁决路径：弹层开启期间卡不渲染；裁决提交（乐观置 running）后卡恢复为运行中占线形态', async () => {
    installDispatcher('awaiting_approval')
    stubRectHeight(148)
    wrapper = mount(App, { attachTo: document.body, global: { plugins: [createPinia(), router, i18n] } })
    await router.push(`/thread/${THREAD_ID_FAST}`)
    await flushPromises()

    expect(document.querySelector('[data-testid="hitl-sheet"]')).not.toBeNull()
    expect(wrapper!.find('[data-testid="follow-bar"]').exists()).toBe(false)
    expect(wrapper!.find('.fab-above-input').exists()).toBe(false)
    expect(wrapper!.find('.follow-card-host').attributes('style')).toContain('min-height: 148px')

    // 裁决提交（「两者都要」）→ decideApproval POST-first 乐观置 running → 弹层随状态关闭
    const choice = document.querySelector('[data-testid="approval-choice-both"]') as HTMLButtonElement | null
    expect(choice).not.toBeNull()
    choice!.click()
    await flushPromises()
    expect(document.querySelector('[data-testid="hitl-sheet"]')).toBeNull()
    // 卡恢复为运行中占线形态：stop-btn 在位（canStop=true——占线判定面互不侵入的另一半）、fab 恢复
    expect(wrapper!.find('[data-testid="follow-bar"]').exists()).toBe(true)
    expect(wrapper!.find('[data-testid="follow-bar"] [data-testid="stop-btn"]').exists()).toBe(true)
    expect(wrapper!.find('.fab-above-input').exists()).toBe(true)
    expect(wrapper!.find('.follow-card-host').attributes('style') ?? '').not.toContain('min-height')
  })

  it('reselect 重选：弹层开启期间卡不渲染；× 非破坏性关闭后卡恢复 + submit-btn 在位 + 焦点返还 textarea', async () => {
    installDispatcher('completed')
    stubRectHeight(148)
    // attachTo 同上（焦点返还断言需要真实文档树）
    wrapper = mount(App, { attachTo: document.body, global: { plugins: [createPinia(), router, i18n] } })
    await router.push(`/thread/${THREAD_ID_FAST}`)
    await flushPromises()

    // 前置：approved completed 回看态折叠条 + 重选入口（容器层独立成行——不依赖展开面）；
    // 终态非占线：submit-btn 在位（canStop=false）
    expect(wrapper!.find('[data-testid="approval-recall-strip"]').exists()).toBe(true)
    expect(wrapper!.find('[data-testid="follow-bar"]').exists()).toBe(true)
    expect(wrapper!.find('[data-testid="follow-bar"] [data-testid="submit-btn"]').exists()).toBe(true)
    await wrapper!.find('[data-testid="approval-recall-reselect"]').trigger('click')
    await flushPromises()

    // 重选弹层挂载即开（mode=reselect）→ 追问卡不渲染
    expect(document.querySelector('[data-testid="hitl-sheet"]')).not.toBeNull()
    expect(wrapper!.find('[data-testid="follow-bar"]').exists()).toBe(false)
    expect(wrapper!.find('.fab-above-input').exists()).toBe(false)

    // × 关闭（reselect confirmClose=false 直达 close——非破坏性 dismiss）→ 追问卡恢复
    const closeBtn = document.querySelector('[data-testid="hitl-close"]') as HTMLButtonElement | null
    expect(closeBtn).not.toBeNull()
    closeBtn!.click()
    await flushPromises()
    expect(document.querySelector('[data-testid="hitl-sheet"]')).toBeNull()
    expect(wrapper!.find('[data-testid="follow-bar"]').exists()).toBe(true)
    expect(wrapper!.find('.follow-card-host').attributes('style') ?? '').not.toContain('min-height')
    // 占线判定面：completed 终态非占线——submit-btn 在位
    expect(wrapper!.find('[data-testid="follow-bar"] [data-testid="submit-btn"]').exists()).toBe(true)
    // 关闭后焦点返还 textarea（与 live 取消路径同机制——reselect 形态共用同一派生面）
    const textarea = wrapper!.find('[data-testid="follow-bar"] textarea')
    expect(document.activeElement).toBe(textarea.element)
  })
})
