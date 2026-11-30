/**
 * test/component/approval-sheet-reselect.test.ts — ApprovalSheet 复用弹窗·重选模式（v1.46 增，
 * HITL 手动重选：props 驱动 mode:'first'|'reselect' 区分；ask 审计定案约束②③④）。
 *
 * 本文件只覆盖 reselect 模式新增交互面；**首次审批路径零改动由既有 approval-sheet.test.ts
 * 锁死（G3 锁——该文件零改动全绿即首审回归证据）**。
 *
 * 覆盖：
 *   - mode=reselect：标题区分（重新选择检索范围）、弱取消钮（取消本轮）不渲染、倒计时面关停
 *     （新轮无服务端 expires_at 源）
 *   - 预览区：源轮 approvalPreviews 缓存在场 → 逐条渲染；刷新场景（approved 不投影 previews
 *     → 缓存 null）→ 降级文案，零预览卡（ask 约束③）
 *   - 提交 = 同 query 走追问端点携带 hitl_scope_override/hitl_reselect_of（不再调
 *     /turns/{id}/approval——那是同轮决定语义）；四选项前三直取一击、custom 展开取
 *     customRange 三值之一（custom 不是 override 值）；note 输入框隐藏（新轮无 note 承载）
 *   - 失败：toast + 弹层内错误条 + 弹层保留可重试（不 emit submitted）
 *   - × 关闭 = 非破坏性 dismiss（零 POST——源轮已裁决，绝不触发 cancel/approval）
 */
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { apiPost } from '@/api/client'
import { toast } from '@/composables/toast'
import { i18n } from '@/i18n'
import ApprovalSheet from '@/components/answer/ApprovalSheet.vue'
import { useTurnStore } from '@/stores/turn'
import { MockEventSource } from '../helpers/mockEventSource'

const THREAD_ID = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'
const TURN_ID = 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b'
const NEW_TURN_ID = 'd31b9d74-2a41-4f6e-b3c2-5d6e7f809a2c'

const normalizeState = vi.hoisted(() => ({ code: 'network_error', message: '网络异常，请稍后重试' }))

vi.mock('@/api/client', () => ({
  apiPost: vi.fn(),
  apiGet: vi.fn(),
  API_BASE_URL: '',
  normalizeError: () => ({
    name: 'ApiError',
    code: normalizeState.code,
    message: normalizeState.message,
  }),
}))

vi.mock('@/composables/toast', () => ({
  toast: vi.fn(),
}))

const mockedPost = vi.mocked(apiPost)
const mockedToast = vi.mocked(toast)

function makePreview(index: number) {
  return {
    kb_doc_id: '9a77f0e1-1c3b-4e5a-9d8f-0a1b2c3d4e5f',
    chunk_id: `5c2e8a3b-2d4f-4a6b-8c9d-${String(index).padStart(12, '0')}`,
    title: '内部设计文档-检索融合.md',
    heading_path: ['知识库', '检索融合', 'RRF 融合'],
    excerpt: 'KB 候选与网络候选合并后统一 rerank（≤200 字符，服务端截断）',
    query_index: index,
  }
}

/** 种子已裁决源轮（approved 形态——重选入口的挂载前提；approvalPreviews=流式域缓存） */
async function seedApproved(withPreviews = true) {
  mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: TURN_ID, status: 'running' })
  const store = useTurnStore()
  await store.ask('KB 里怎么融合检索？', 'fast')
  const turn = store.turns[TURN_ID]!
  turn.approval = { status: 'approved', choice: 'kb_only', decided_by: 'user' }
  turn.approvalPreviews = withPreviews ? [makePreview(0)] : null
  return store
}

/** 挂载重选模式弹层（anchorEl=null 贴视口底退化形态） */
function mountReselect() {
  return mount(ApprovalSheet, {
    props: { turnId: TURN_ID, anchorEl: null, mode: 'reselect' as const },
    global: { plugins: [i18n] },
  })
}

const sheet = (): Element | null => document.querySelector('[data-testid="hitl-sheet"]')
const previews = (): NodeListOf<Element> => document.querySelectorAll('[data-testid^="approval-preview-"]')

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  normalizeState.code = 'network_error'
  normalizeState.message = '网络异常，请稍后重试'
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-11-01T08:12:06Z'))
  document.body.innerHTML = ''
  MockEventSource.reset()
  vi.stubGlobal('EventSource', MockEventSource)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('重弹形态（mode=reselect）：标题/文案/关闭语义区分首次审批', () => {
  it('标题=重新选择检索范围（aria-label 同源）；弱取消钮「取消本轮」不渲染；倒计时面关停（无 expires_at 源，超点提示不出现）', async () => {
    await seedApproved()
    const w = mountReselect()
    await flushPromises()
    const panel = sheet()
    expect(panel).not.toBeNull()
    expect(panel!.getAttribute('aria-label')).toBe('重新选择检索范围')
    expect(document.querySelector('[data-testid="hitl-cancel"]')).toBeNull()
    vi.setSystemTime(new Date('2026-11-01T09:12:06Z'))
    vi.advanceTimersByTime(1100)
    await flushPromises()
    expect(document.querySelector('[data-testid="hitl-timeout-hint"]')).toBeNull()
    w.unmount()
  })

  it('× 关闭 = 非破坏性 dismiss：零关闭确认区、零 POST（源轮已裁决——绝不触发 cancel/approval），emit close', async () => {
    await seedApproved()
    const w = mountReselect()
    await flushPromises()
    document.querySelector<HTMLButtonElement>('[data-testid="hitl-close"]')!.click()
    await flushPromises()
    expect(document.querySelector('[data-testid="hitl-close-confirm"]')).toBeNull()
    expect(mockedPost).not.toHaveBeenCalledWith(`/api/v1/turns/${TURN_ID}/cancel`)
    expect(mockedPost).not.toHaveBeenCalledWith(`/api/v1/turns/${TURN_ID}/approval`, expect.anything())
    expect(w.emitted('close')).toHaveLength(1)
    w.unmount()
  })
})

describe('预览区（ask 约束③：刷新场景 approved 不投影 previews → 降级文案）', () => {
  it('源轮预览缓存在场：逐条渲染（复用弹窗预览形态）', async () => {
    await seedApproved(true)
    const w = mountReselect()
    await flushPromises()
    expect(previews().length).toBe(1)
    expect(document.querySelector('[data-testid="approval-reselect-preview-empty"]')).toBeNull()
    w.unmount()
  })

  it('刷新场景（approvalPreviews=null）：降级文案渲染、零预览卡', async () => {
    await seedApproved(false)
    const w = mountReselect()
    await flushPromises()
    expect(previews().length).toBe(0)
    const fallback = document.querySelector('[data-testid="approval-reselect-preview-empty"]')
    expect(fallback).not.toBeNull()
    expect(fallback!.textContent).toContain('未保留')
    w.unmount()
  })
})

describe('重选提交（同 query 走追问端点携带 override——零 /approval 调用）', () => {
  it('点「仅知识库」→ POST /api/v1/threads/{threadId}/turns 体含 query/mode/hitl_scope_override/hitl_reselect_of；/approval 零调用；成功 emit submitted（payload=StartTurnData）', async () => {
    await seedApproved()
    const w = mountReselect()
    await flushPromises()
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: NEW_TURN_ID, status: 'running' })
    document.querySelector<HTMLButtonElement>('[data-testid="approval-choice-kb_only"]')!.click()
    await flushPromises()
    expect(mockedPost).toHaveBeenCalledWith(`/api/v1/threads/${THREAD_ID}/turns`, {
      query: 'KB 里怎么融合检索？',
      mode: 'fast',
      hitl_scope_override: 'kb_only',
      hitl_reselect_of: TURN_ID,
    })
    expect(mockedPost).not.toHaveBeenCalledWith(`/api/v1/turns/${TURN_ID}/approval`, expect.anything())
    const submitted = w.emitted('submitted')
    expect(submitted).toHaveLength(1)
    expect(submitted![0]![0]).toEqual({ thread_id: THREAD_ID, turn_id: NEW_TURN_ID, status: 'running' })
    w.unmount()
  })

  it('custom 展开：note 输入框/计数/截断提示隐藏（新轮无 note 承载），范围三钮在场；点 web_only 范围钮 → override=web_only（customRange 三值落位）', async () => {
    await seedApproved()
    const w = mountReselect()
    await flushPromises()
    document.querySelector<HTMLButtonElement>('[data-testid="approval-custom-toggle"]')!.click()
    await flushPromises()
    expect(document.querySelector('[data-testid="approval-custom"]')).not.toBeNull()
    expect(document.querySelector('[data-testid="approval-note"]')).toBeNull()
    expect(document.querySelector('[data-testid="approval-note-count"]')).toBeNull()
    expect(document.querySelector('[data-testid="approval-note-limit"]')).toBeNull()
    mockedPost.mockResolvedValueOnce({ thread_id: THREAD_ID, turn_id: NEW_TURN_ID, status: 'running' })
    document.querySelector<HTMLButtonElement>('[data-testid="approval-custom-choice-web_only"]')!.click()
    await flushPromises()
    expect(mockedPost).toHaveBeenCalledWith(`/api/v1/threads/${THREAD_ID}/turns`, expect.objectContaining({
      hitl_scope_override: 'web_only',
      hitl_reselect_of: TURN_ID,
    }))
    expect(mockedPost).not.toHaveBeenCalledWith(`/api/v1/turns/${TURN_ID}/approval`, expect.anything())
    w.unmount()
  })

  it('提交失败（网络错）：toast + 弹层内错误条 role=alert + 弹层保留、不 emit submitted；按钮复位可重试', async () => {
    await seedApproved()
    const w = mountReselect()
    await flushPromises()
    mockedPost.mockRejectedValueOnce(new Error('network'))
    document.querySelector<HTMLButtonElement>('[data-testid="approval-choice-kb_only"]')!.click()
    await flushPromises()
    expect(mockedToast).toHaveBeenCalledWith('网络异常，请稍后重试')
    const err = document.querySelector('[data-testid="hitl-error"]')
    expect(err).not.toBeNull()
    expect(err!.getAttribute('role')).toBe('alert')
    expect(err!.textContent).toContain('网络异常，请稍后重试')
    expect(sheet()).not.toBeNull()
    expect(w.emitted('submitted')).toBeUndefined()
    expect(document.querySelector<HTMLButtonElement>('[data-testid="approval-choice-kb_only"]')!.disabled).toBe(false)
    w.unmount()
  })
})
