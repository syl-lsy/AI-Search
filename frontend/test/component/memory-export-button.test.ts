/**
 * test/component/memory-export-button.test.ts — MemoryExportButton 导出钮
 * （frontend-api.md §5 Memory 管理面 P1 组件族 v1.52；memory-api §4.9 GET /memory/export
 * FileResponse 不走信封——apiDownload → Blob → a.download 触发保存，§2「直接请求/保存」惯例；
 * 文件名 = 契约模式 memories_{YYYYMMDD}_{HHmm}.json）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/client'
import * as memoryApi from '@/api/memory'
import MemoryExportButton from '@/components/memory/MemoryExportButton.vue'
import { i18n } from '@/i18n'

vi.mock('@/api/memory', () => ({
  fetchSettings: vi.fn(),
  updateSettings: vi.fn(),
  fetchItems: vi.fn(),
  fetchMemory: vi.fn(),
  fetchProfile: vi.fn(),
  addItem: vi.fn(),
  editItem: vi.fn(),
  removeItem: vi.fn(),
  clearAll: vi.fn(),
  exportMemory: vi.fn(),
  saveProfile: vi.fn(),
  restoreItem: vi.fn(),
  loadConflicts: vi.fn(),
  resolveConflict: vi.fn(),
}))

vi.mock('@/composables/toast', () => ({
  toast: vi.fn(),
}))

const mockedExportMemory = vi.mocked(memoryApi.exportMemory)

let createdObjectUrls: string[]
let clickedAnchors: HTMLAnchorElement[]

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  document.body.innerHTML = ''
  createdObjectUrls = []
  clickedAnchors = []
  vi.stubGlobal('URL', {
    ...URL,
    createObjectURL: vi.fn(() => {
      const url = `blob:mock-${createdObjectUrls.length}`
      createdObjectUrls.push(url)
      return url
    }),
    revokeObjectURL: vi.fn(),
  })
  const origCreate = document.createElement.bind(document)
  vi.spyOn(document, 'createElement').mockImplementation((tag: string) => {
    const el = origCreate(tag)
    if (tag === 'a') {
      const anchor = el as HTMLAnchorElement
      Object.defineProperty(anchor, 'click', {
        value: vi.fn(function click(this: HTMLAnchorElement) {
          clickedAnchors.push(this)
        }),
        writable: true,
      })
    }
    return el
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  document.body.innerHTML = ''
})

function mountButton() {
  return mount(MemoryExportButton, { global: { plugins: [i18n] } })
}

describe('MemoryExportButton（§4.9 导出）', () => {
  it('渲染：导出钮（i18n 文案 + aria-label 同值）', () => {
    const w = mountButton()
    const btn = w.find('[data-testid="memory-export"]')
    expect(btn.exists()).toBe(true)
    expect(btn.text()).toContain('导出')
    expect(btn.attributes('aria-label')).toBe('导出')
    w.unmount()
  })

  it('点击 → store.exportMemory → Blob 经 createObjectURL + a.download 契约文件名模式触发保存 + 成功 toast', async () => {
    const { toast } = await import('@/composables/toast')
    const blob = new Blob(['{}'], { type: 'application/json' })
    mockedExportMemory.mockResolvedValue(blob)
    const w = mountButton()
    await w.find('[data-testid="memory-export"]').trigger('click')
    await flushPromises()

    expect(mockedExportMemory).toHaveBeenCalledTimes(1)
    expect(createdObjectUrls).toHaveLength(1)
    expect(clickedAnchors).toHaveLength(1)
    expect(clickedAnchors[0]!.download).toMatch(/^memories_\d{8}_\d{4}\.json$/)
    expect(toast).toHaveBeenCalledWith('已导出 memories_*.json')
    w.unmount()
  })

  it('在途防重入：请求未决期间再点 no-op（单请求），busy 态 disabled', async () => {
    let resolveExport!: (v: Blob) => void
    mockedExportMemory.mockReturnValue(
      new Promise<Blob>((resolve) => {
        resolveExport = resolve
      }),
    )
    const w = mountButton()
    const btn = w.find('[data-testid="memory-export"]')
    await btn.trigger('click')
    expect(w.find('[data-testid="memory-export"]').attributes('disabled')).toBeDefined()
    await w.find('[data-testid="memory-export"]').trigger('click')
    expect(mockedExportMemory).toHaveBeenCalledTimes(1)

    resolveExport(new Blob(['{}']))
    await flushPromises()
    expect(w.find('[data-testid="memory-export"]').attributes('disabled')).toBeUndefined()
    w.unmount()
  })

  it('失败：toast 服务端 message（§2 信封约定），不触发下载', async () => {
    const { toast } = await import('@/composables/toast')
    mockedExportMemory.mockRejectedValue(new ApiError('500001', '网络异常，请稍后重试'))
    const w = mountButton()
    await w.find('[data-testid="memory-export"]').trigger('click')
    await flushPromises()

    expect(toast).toHaveBeenCalledWith('网络异常，请稍后重试')
    expect(clickedAnchors).toHaveLength(0)
    expect(createdObjectUrls).toHaveLength(0)
    w.unmount()
  })
})
