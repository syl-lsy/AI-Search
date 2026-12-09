/**
 * test/component/kb-chunk-drilldown-image.test.ts — KbChunkDrilldown 图片 chunk 展示块
 * （KB 图片管线批 4；frontend-api.md §5 KbChunkDrilldown 行 v1.54；api.md §4.6 `image?` 块 v1.57）。
 *
 * 契约口径：响应含 `image` 块时在正文上方展示图片——src 取 image.url 同形（经 kbImageUrl
 * 由 image_id 构造——§4 v1.54「均经此构造」）**拼 API_BASE_URL 惯例**（ImageCardRow kbSrc
 * 同源——直连形态 origin+完整路径；评审 P2-7 归位：裸相对路径在 VITE_API_BASE_URL 配置且
 * 无 /api 代理的生产构建下恒 404）；width/height 用作属性与固定宽高比占位容器
 * （防 CLS；无尺寸回落固定比例）；懒加载（loading=lazy + decoding=async）；加载失败降级
 * 占位块「图片不可用」（answer.kbImageUnavailable）不报错红、不 toast；caption content
 * 照常渲染于图片下方；无 image 块零变更（回归）。
 */
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { toast } from '@/composables/toast'
import KbChunkDrilldown from '@/components/answer/KbChunkDrilldown.vue'
import { i18n } from '@/i18n'
import type { KbChunkDetail, KbDocument } from '@/types/api'

vi.mock('@/composables/toast', () => ({ toast: vi.fn() }))
const mockedToast = vi.mocked(toast)

/** 测试环境注入非空 API_BASE_URL（vitest 缺省为空串会掩盖「裸相对路径 vs 前缀构造」分歧——
 * P2-7 回归面：VITE_API_BASE_URL 配置形态下构造结果必须带前缀，与 ImageCardRow kbSrc 同源）。
 * vi.hoisted：vi.mock 工厂提升到文件顶，须同升才能引用 */
const TEST_API_BASE = vi.hoisted(() => 'http://api.example.test')
vi.mock('@/api/client', async () => {
  const actual = await vi.importActual<typeof import('@/api/client')>('@/api/client')
  return { ...actual, API_BASE_URL: TEST_API_BASE }
})

const CHUNK_BASE: KbChunkDetail = {
  chunk_id: '5c2e0001-0000-4000-8000-000000000001',
  document_id: '9a770001-0000-4000-8000-000000000002',
  document_title: '内部设计文档-检索融合.md',
  content: '该图为系统架构示意图：数据流自左向右经归一化进入索引。',
  heading_path: ['第三章 检索融合'],
  page: 31,
  paragraph: 2,
}

const IMAGE_REF = {
  image_id: 'b2c3d4e5-0000-4000-8000-000000000003',
  url: '/api/v1/kb/images/b2c3d4e5-0000-4000-8000-000000000003',
  width: 1024,
  height: 768,
  content_type: 'image/png',
}

function chunkWith(overrides: Partial<KbChunkDetail> = {}): KbChunkDetail {
  return { ...CHUNK_BASE, ...overrides }
}

function mountModal(chunk: KbChunkDetail | null) {
  return mount(KbChunkDrilldown, {
    props: { open: true, chunk, doc: null as KbDocument | null, unavailable: false },
    global: { plugins: [i18n] },
    attachTo: document.body,
  })
}

const drill = (): Element | null => document.querySelector('[data-testid="kb-chunk-drilldown"]')

beforeEach(() => {
  document.body.innerHTML = ''
  vi.clearAllMocks()
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('KbChunkDrilldown — 图片块（§5 v1.54）', () => {
  it('响应含 image 块 → 正文上方渲染图片（DOM 序：image 在 content 之前）', () => {
    mountModal(chunkWith({ image: IMAGE_REF }))
    const face = drill()!.querySelector('.chunk-face')!
    const imgBox = face.querySelector('[data-testid="kb-chunk-image"]')
    const content = face.querySelector('[data-testid="kb-chunk-content"]')
    expect(imgBox).not.toBeNull()
    expect(content).not.toBeNull()
    expect(imgBox!.compareDocumentPosition(content!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('src 经 API_BASE_URL + kbImageUrl 由 image_id 构造（ImageCardRow kbSrc 同源——前缀形态）+ width/height 属性 + 懒加载', () => {
    mountModal(chunkWith({ image: IMAGE_REF }))
    const img = drill()!.querySelector<HTMLImageElement>('[data-testid="kb-chunk-image"] img')!
    expect(img.getAttribute('src')).toBe(`${TEST_API_BASE}/api/v1/kb/images/${IMAGE_REF.image_id}`)
    expect(img.getAttribute('src')).toBe(`${TEST_API_BASE}${IMAGE_REF.url}`)
    expect(img.getAttribute('width')).toBe(String(IMAGE_REF.width))
    expect(img.getAttribute('height')).toBe(String(IMAGE_REF.height))
    expect(img.getAttribute('loading')).toBe('lazy')
    expect(img.getAttribute('decoding')).toBe('async')
  })

  it('固定宽高比占位容器（aspect-ratio 由 image.width/height 计算——防 CLS）', () => {
    mountModal(chunkWith({ image: IMAGE_REF }))
    const frame = drill()!.querySelector<HTMLElement>('[data-testid="kb-chunk-image"] .kb-image-frame')!
    expect(frame.style.aspectRatio).toBe('1024 / 768')
  })

  it('image 尺寸异常（0/负值防御）→ 回落固定比例占位（仍防 CLS）', () => {
    mountModal(chunkWith({ image: { ...IMAGE_REF, width: 0, height: 0 } }))
    const frame = drill()!.querySelector<HTMLElement>('[data-testid="kb-chunk-image"] .kb-image-frame')!
    expect(frame.style.aspectRatio).not.toBe('0 / 0')
    expect(frame.style.aspectRatio).not.toBe('')
  })

  it('加载失败（onerror）→ 占位块「图片不可用」，不报错红、不 toast；宽高比占位保留', async () => {
    const w = mountModal(chunkWith({ image: IMAGE_REF }))
    const img = document.querySelector('[data-testid="kb-chunk-image"] img')!
    img.dispatchEvent(new Event('error'))
    await flushPromises()
    const failed = document.querySelector('[data-testid="kb-chunk-image-failed"]')
    expect(failed).not.toBeNull()
    expect(failed!.textContent).toContain('图片不可用')
    const frame = document.querySelector<HTMLElement>('[data-testid="kb-chunk-image"] .kb-image-frame')
    expect(frame).not.toBeNull()
    expect(frame!.style.aspectRatio).not.toBe('')
    expect(mockedToast).not.toHaveBeenCalled()
    void w
  })

  it('caption content 照常渲染于图片下方（图片 chunk 的 caption 文本不丢）', () => {
    mountModal(chunkWith({ image: IMAGE_REF }))
    expect(drill()!.querySelector('[data-testid="kb-chunk-content"]')!.textContent).toContain(
      '该图为系统架构示意图',
    )
  })

  it('无 image 块 → 零变更回归（无图片块、content 照常）', () => {
    mountModal(chunkWith())
    expect(drill()!.querySelector('[data-testid="kb-chunk-image"]')).toBeNull()
    expect(drill()!.querySelector('[data-testid="kb-chunk-image-failed"]')).toBeNull()
    expect(drill()!.querySelector('[data-testid="kb-chunk-content"]')).not.toBeNull()
  })

  it('换轮重开：上一轮失败态不复用（chunk 更新 → 失败态复位）', async () => {
    const w = mountModal(chunkWith({ image: IMAGE_REF }))
    document.querySelector('[data-testid="kb-chunk-image"] img')!.dispatchEvent(new Event('error'))
    await flushPromises()
    expect(document.querySelector('[data-testid="kb-chunk-image-failed"]')).not.toBeNull()
    const next = chunkWith({ chunk_id: '5c2e0002-0000-4000-8000-000000000009', image: { ...IMAGE_REF, image_id: 'c3d4e5f6-0000-4000-8000-000000000004' } })
    await w.setProps({ chunk: next })
    await flushPromises()
    expect(document.querySelector('[data-testid="kb-chunk-image-failed"]')).toBeNull()
    expect(document.querySelector('[data-testid="kb-chunk-image"] img')!.getAttribute('src')).toBe(
      `${TEST_API_BASE}/api/v1/kb/images/${next.image!.image_id}`,
    )
  })
})
