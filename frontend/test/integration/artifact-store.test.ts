/**
 * test/integration/artifact-store.test.ts — artifactStore 对 api/artifacts.ts 唯一出口的联装
 * （REQ-024/A11，api.md §5.2 消费面；frontend-api.md §5 ArtifactPanel 行「artifactStore（GET
 * artifacts）」数据源面）。
 *
 * 覆盖（ask ④ integration 面「store 拉取、失败静默」）：
 *   - 门控：has_artifacts=false（纯 fast 线程）→ 零网络请求（A11 第二条 GWT 前半——拉取也不发生）；
 *   - 拉取：has_artifacts=true → GET /api/v1/threads/{id}/artifacts 恰一次 + items/total/loaded 落位；
 *   - 条目守卫：畸形行静默丢弃（沿 followups 先例）、total 保持原值；
 *   - 失败静默：错误信封/网络错 → failed=true、零 toast 零 throw（产物区是附属面，零阻断答案渲染）；
 *   - done 对账刷新：refreshOnTurnSettled → 再拉取；in-flight 去重（并发刷新合并为一次追加拉取）；
 *   - 切线程竞态：慢响应到达时线程已切 → 过期响应整包丢弃（不污染新线程态）。
 *
 * 联装形态：真实 client.ts + 自定义 adapter 截获（沿 api-modules/kb-api.test.ts 先例，零触网）。
 */
import { AxiosError, AxiosHeaders } from 'axios'
import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, client } from '@/api/client'
import { asEnvelope } from '@/mocks/envelope'
import { useArtifactStore } from '@/stores/artifact'
import type { ArtifactListItem } from '@/types/api'

const THREAD_A = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'
const THREAD_B = 'b2a4c6e8-1357-4f9b-a1c3-5d7f9b1d3f51'

const captured: InternalAxiosRequestConfig[] = []

/** 通用条目构造（§5.2 八键；可覆盖任意键） */
function artifact(partial: Partial<ArtifactListItem>): ArtifactListItem {
  return {
    artifact_id: 'b0af0001-0000-4000-8000-000000000001',
    artifact_type: 'report',
    filename: 'report_20261101_1614.md',
    size_bytes: 18342,
    content_type: 'text/markdown',
    turn_id: 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b',
    created_at: '2026-11-01T08:14:40Z',
    download_path: `/api/v1/threads/${THREAD_A}/artifacts/b0af0001-0000-4000-8000-000000000001/download`,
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
      download_path: `/api/v1/threads/${THREAD_A}/artifacts/1f9e0002-0000-4000-8000-000000000002/download`,
    }),
  ],
}

const originalAdapter = client.defaults.adapter

beforeEach(() => {
  setActivePinia(createPinia())
  captured.length = 0
})

afterEach(() => {
  client.defaults.adapter = originalAdapter
  vi.restoreAllMocks()
})

describe('artifactStore（§5.2 消费面：门控 / 拉取 / 失败静默 / 刷新 / 竞态）', () => {
  it('门控：has_artifacts=false（纯 fast 线程）→ 零网络请求、items 空（A11 第二条 GWT 前半）', async () => {
    client.defaults.adapter = vi.fn() as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, false)
    await flushPromises()
    expect(captured.length).toBe(0)
    expect(store.items).toEqual([])
    expect(store.loaded).toBe(false)
    expect(store.hasArtifacts).toBe(false)
  })

  it('拉取：has_artifacts=true → GET /threads/{id}/artifacts 恰一次 + items/total/loaded 落位', async () => {
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      return { data: asEnvelope(listFixture), status: 200, statusText: 'OK', headers: new AxiosHeaders(), config }
    }) as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, true)
    await flushPromises()
    expect(captured.length).toBe(1)
    expect(captured[0]?.method).toBe('get')
    expect(captured[0]?.url).toBe(`/api/v1/threads/${THREAD_A}/artifacts`)
    expect(store.items).toHaveLength(2)
    expect(store.total).toBe(2)
    expect(store.loaded).toBe(true)
    expect(store.failed).toBe(false)
    expect(store.items[0]?.filename).toBe('report_20261101_1614.md')
    expect(store.items[1]?.artifact_type).toBe('code_output')
  })

  it('条目守卫：畸形行静默丢弃（total 保持原值），合法行保留', async () => {
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      return {
        data: asEnvelope({
          total: 3,
          items: [
            artifact({}),
            artifact({ artifact_id: 'not-a-uuid' }), // id 非 UUID → 丢
            { artifact_id: '1f9e0002-0000-4000-8000-000000000002', artifact_type: 'image', filename: 'x' }, // 枚举外/缺键 → 丢
          ],
        }),
        status: 200,
        statusText: 'OK',
        headers: new AxiosHeaders(),
        config,
      }
    }) as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, true)
    await flushPromises()
    expect(store.items).toHaveLength(1)
    expect(store.items[0]?.artifact_type).toBe('report')
    expect(store.total).toBe(3)
    expect(store.loaded).toBe(true)
  })

  it('失败静默：业务错误信封（如 404001——§5.2 后端未实装期真服务形态）→ failed=true、零 toast 零 throw、答案渲染零阻断', async () => {
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      throw new ApiError('404001', '线程不存在')
    }) as unknown as AxiosAdapter
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const store = useArtifactStore()
    store.syncThread(THREAD_A, true) // syncThread 为 fire-and-forget（void）——静默语义由状态面承载
    await flushPromises()
    expect(captured.length).toBe(1)
    expect(store.failed).toBe(true)
    expect(store.loaded).toBe(false)
    expect(store.items).toEqual([])
    expect(warnSpy).toHaveBeenCalled() // 静默留痕路径（非 throw 逃逸——逃逸会成为 unhandled rejection 使本用例崩）
    warnSpy.mockRestore()
  })

  it('失败静默：网络层异常（axios reject）同口径——failed=true 不抛出', async () => {
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      throw new AxiosError('Network Error')
    }) as unknown as AxiosAdapter
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const store = useArtifactStore()
    store.syncThread(THREAD_B, true)
    await flushPromises()
    expect(store.failed).toBe(true)
    expect(store.loaded).toBe(false)
    warnSpy.mockRestore()
  })

  it('done 对账刷新：refreshOnTurnSettled → 第二次拉取（终态收敛后列表增量可被拾取）', async () => {
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      return { data: asEnvelope(listFixture), status: 200, statusText: 'OK', headers: new AxiosHeaders(), config }
    }) as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, true)
    await flushPromises()
    expect(captured.length).toBe(1)
    store.refreshOnTurnSettled()
    await flushPromises()
    expect(captured.length).toBe(2)
    expect(captured[1]?.url).toBe(`/api/v1/threads/${THREAD_A}/artifacts`)
  })

  it('门控保持：has_artifacts=false 时 refreshOnTurnSettled 仍零请求（fast 线程全程零产物请求）', async () => {
    client.defaults.adapter = vi.fn() as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, false)
    store.refreshOnTurnSettled()
    await flushPromises()
    expect(captured.length).toBe(0)
  })

  it('in-flight 去重：刷新风暴合并——在途期间的重入只补一次追加拉取', async () => {
    let release!: () => void
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    let calls = 0
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      calls += 1
      if (calls === 1) await gate // 首拉挂起，制造 in-flight 窗口
      return { data: asEnvelope(listFixture), status: 200, statusText: 'OK', headers: new AxiosHeaders(), config }
    }) as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, true)
    store.refreshOnTurnSettled()
    store.refreshOnTurnSettled()
    store.refreshOnTurnSettled()
    await flushPromises()
    expect(captured.length).toBe(1) // 在途窗口内零并发
    release()
    await flushPromises()
    expect(captured.length).toBe(2) // 挂起期重入合并为一次追加
    await flushPromises()
    expect(captured.length).toBe(2)
    expect(store.loaded).toBe(true)
  })

  it('切线程竞态：线程 A 慢响应到达时已切线程 B（门控 false）→ 过期响应整包丢弃', async () => {
    let release!: () => void
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    let calls = 0
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      calls += 1
      if (calls === 1) await gate
      return { data: asEnvelope(listFixture), status: 200, statusText: 'OK', headers: new AxiosHeaders(), config }
    }) as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, true) // 挂起在途
    store.syncThread(THREAD_B, false) // 切线程 B（纯 fast）
    release()
    await flushPromises()
    expect(store.threadId).toBe(THREAD_B)
    expect(store.items).toEqual([]) // A 的过期行不落入 B
    expect(store.failed).toBe(false)
    expect(store.loaded).toBe(false)
    expect(store.hasArtifacts).toBe(false)
  })

  it('切线程竞态（双门控 true）：A 慢响应在途时切 B → A 返回后 B 的拉取必须补发（收尾修复轮 F-C——挂起重入按目标线程追踪，不因过期响应被清）', async () => {
    let release!: () => void
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    let calls = 0
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      calls += 1
      if (calls === 1) await gate // call#1=A 首拉挂起（制造 in-flight 窗口）
      return { data: asEnvelope(listFixture), status: 200, statusText: 'OK', headers: new AxiosHeaders(), config }
    }) as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, true) // A 首拉在途
    store.refreshOnTurnSettled() // A 在途窗口重入（合并标记=A）
    store.syncThread(THREAD_B, true) // 切 B（门控 true）：reset → load → inFlight → 重入标记=B
    release() // A 的慢响应返回（过期整包丢弃）
    await flushPromises()
    expect(captured.length).toBe(2) // B 的补发必须发生（A 过期返回后调度）
    expect(captured[1]?.url).toBe(`/api/v1/threads/${THREAD_B}/artifacts`)
    expect(store.threadId).toBe(THREAD_B)
    expect(store.hasArtifacts).toBe(true)
    expect(store.items).toHaveLength(2)
    expect(store.loaded).toBe(true)
    await flushPromises()
    expect(captured.length).toBe(2) // 补发收敛，零额外请求
  })
})

describe('M7 门控翻转（frontend-api.md §4 artifactStore 行 v1.56 / REQ-077/A63⑥——artifact.ts:19「页内首轮不翻转」缺口治本）', () => {
  it('markArtifactsLocally：门控 false 时本地置 hasArtifacts=true（先翻转后刷新）→ load 立即发起', async () => {
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      return { data: asEnvelope(listFixture), status: 200, statusText: 'OK', headers: new AxiosHeaders(), config }
    }) as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, false) // 2.3 初始投影 false（页内首轮新产出产物场景）
    await flushPromises()
    expect(captured.length).toBe(0)
    store.markArtifactsLocally(THREAD_A)
    expect(store.hasArtifacts).toBe(true) // 先翻转（同步置位，不等 ThreadDetail 重取）
    await flushPromises()
    expect(captured.length).toBe(1) // 后刷新（load 立即发起）
    expect(captured[0]?.url).toBe(`/api/v1/threads/${THREAD_A}/artifacts`)
    expect(store.loaded).toBe(true)
    expect(store.items).toHaveLength(2)
  })

  it('markArtifactsLocally：tid 与当前同步线程不匹配 → 不翻转零请求（防旧线程 done 晚到污染当前线程门控）', async () => {
    client.defaults.adapter = vi.fn() as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, false)
    store.markArtifactsLocally(THREAD_B) // 旧线程 B 的 done 晚到——当前线程是 A
    await flushPromises()
    expect(store.hasArtifacts).toBe(false)
    expect(captured.length).toBe(0)
  })

  it('markArtifactsLocally：ThreadDetail 重取不回翻——翻转后 2.3 重同步（服务端此时亦为 true）→ 门控保持 true', async () => {
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      return { data: asEnvelope(listFixture), status: 200, statusText: 'OK', headers: new AxiosHeaders(), config }
    }) as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, false)
    store.markArtifactsLocally(THREAD_A)
    await flushPromises()
    expect(store.hasArtifacts).toBe(true)
    // 2.3 重取（用户重进线程/loadThread 重跑）——服务端已落库产物行，投影翻 true：无回翻窗口
    store.syncThread(THREAD_A, true)
    await flushPromises()
    expect(store.hasArtifacts).toBe(true)
    expect(store.loaded).toBe(true)
    expect(store.items).toHaveLength(2)
  })

  it('markArtifactsLocally：门控已 true 时幂等零重入（不与 refreshOnTurnSettled 叠加重复拉取）', async () => {
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      return { data: asEnvelope(listFixture), status: 200, statusText: 'OK', headers: new AxiosHeaders(), config }
    }) as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, true)
    await flushPromises()
    expect(captured.length).toBe(1)
    store.markArtifactsLocally(THREAD_A) // 已翻转——幂等早退
    await flushPromises()
    expect(captured.length).toBe(1)
  })

  it('file_gen 行被 load 收入（store 面不过滤——守卫 v1.56 枚举通过；面板过滤归组件层 §5 v1.56/OQ-64）', async () => {
    client.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      captured.push(config)
      return {
        data: asEnvelope({
          total: 2,
          items: [
            artifact({}),
            artifact({
              artifact_id: '1f9e0002-0000-4000-8000-000000000002',
              artifact_type: 'file_gen',
              filename: '环境配置指南.pdf',
              content_type: 'application/pdf',
              created_at: '2026-12-24T00:00:00Z',
              download_path: `/api/v1/threads/${THREAD_A}/artifacts/1f9e0002-0000-4000-8000-000000000002/download`,
            }),
          ],
        }),
        status: 200,
        statusText: 'OK',
        headers: new AxiosHeaders(),
        config,
      }
    }) as unknown as AxiosAdapter
    const store = useArtifactStore()
    store.syncThread(THREAD_A, true)
    await flushPromises()
    expect(store.items).toHaveLength(2) // file_gen 行过 isArtifactListItem（v1.56 枚举）正常收入
    expect(store.items[1]?.artifact_type).toBe('file_gen')
    expect(store.total).toBe(2)
  })
})
