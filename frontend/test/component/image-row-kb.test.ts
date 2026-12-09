/**
 * test/component/image-row-kb.test.ts — ImageCardRow origin 二分支（KB 图片管线批 4）。
 *
 * 契约口径（frontend-api.md §3 images 行 v1.54 / §5 ImageCardRow 行 v1.54；api.md §4.10）：
 *   - origin 缺省（web 图）分支逐字节现状——`source_url` 外链可点、协议白名单 ^https?://、
 *     onerror 静默隐藏（既有 image-row.test.ts 为冻结基线，本文件显式钉「混合数组二分」回归）；
 *   - origin:"kb" 分支：src = 同源相对 URL 直用（拼 API_BASE_URL 惯例——attachSrc 先例）、
 *     点击不开外链（无 href/target）→ emit open（AnswerView 链路打开溯源下钻）、
 *     ref_no 存在渲染 data-kb-image 联动锚点（§8.9 缺席不渲染）、
 *     加载失败 → 占位块（图标 + answer.kbImageUnavailable + title），不触 toast、不隐藏。
 */
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { toast } from '@/composables/toast'
import { i18n } from '@/i18n'
import ImageCardRow from '@/components/answer/ImageCardRow.vue'
import { API_BASE_URL } from '@/api/client'
import type { TurnImageItem } from '@/types/api'

vi.mock('@/composables/toast', () => ({ toast: vi.fn() }))
const mockedToast = vi.mocked(toast)

beforeEach(() => {
  vi.clearAllMocks()
})

function mountRow(images: TurnImageItem[]) {
  return mount(ImageCardRow, { props: { images }, global: { plugins: [i18n] } })
}

const KB_URL = '/api/v1/kb/images/a1b2c3d4-0000-4000-8000-000000000001'

describe('缺省回归——origin 缺省（web 图）走既有分支（逐字节现状）', () => {
  it('混合数组：origin 缺省条目仍渲染 a.img-card 外链形态（href/target/_blank），KB 条目渲染 button', () => {
    const w = mountRow([
      { url: 'https://example.com/web.png', source_url: 'https://example.com/page', title: '网页图' },
      { url: KB_URL, origin: 'kb', ref_no: 2, title: '知识库图' },
    ])
    const anchors = w.findAll('a.img-card')
    const buttons = w.findAll('button.img-card')
    expect(anchors).toHaveLength(1)
    expect(buttons).toHaveLength(1)
    expect(anchors[0]!.attributes('href')).toBe('https://example.com/page')
    expect(anchors[0]!.attributes('target')).toBe('_blank')
    // web 条目 src 保持原样直用（不经 KB 相对路径拼装）
    expect(anchors[0]!.find('img').attributes('src')).toBe('https://example.com/web.png')
  })

  it('origin 缺省 + 非白名单 URL：整卡不渲染（协议白名单现状不变——KB 守卫不外溢 web 分支）', () => {
    const w = mountRow([
      { url: 'javascript:alert(1)' },
      { url: KB_URL, origin: 'kb', ref_no: 1 },
    ])
    expect(w.findAll('a.img-card')).toHaveLength(0)
    expect(w.findAll('button.img-card')).toHaveLength(1)
  })

  it('origin 缺省 + 加载失败：静默隐藏该卡（现状——与 KB 失败占位二分可区分）', async () => {
    const w = mountRow([{ url: 'https://example.com/broken.png' }])
    expect(w.findAll('a.img-card')).toHaveLength(1)
    await w.find('img.img-el').trigger('error')
    expect(w.findAll('a.img-card')).toHaveLength(0)
    expect(w.find('[data-testid="kb-image-failed"]').exists()).toBe(false)
  })
})

describe('KB 分支——origin:"kb"（frontend-api §3 images 行 v1.54）', () => {
  it('src = 同源相对 URL 直用（拼 API_BASE_URL 惯例；缺省空串时即相对路径本身）', () => {
    const w = mountRow([{ url: KB_URL, origin: 'kb', ref_no: 1 }])
    const img = w.find('button.img-card img')
    expect(img.attributes('src')).toBe(`${API_BASE_URL}${KB_URL}`)
  })

  it('KB 条目不开外链：无 href/target/rel（不新开外链口径）', () => {
    const w = mountRow([{ url: KB_URL, origin: 'kb', ref_no: 1, title: '架构图' }])
    const btn = w.find('button.img-card')
    expect(btn.attributes('href')).toBeUndefined()
    expect(btn.attributes('target')).toBeUndefined()
    expect(btn.attributes('rel')).toBeUndefined()
  })

  it('ref_no 存在 → data-kb-image 联动锚点；ref_no 缺席 → 无锚点（§8.9）', () => {
    const withRef = mountRow([{ url: KB_URL, origin: 'kb', ref_no: 3 }])
    expect(withRef.find('[data-kb-image="3"]').exists()).toBe(true)
    const noRef = mountRow([{ url: KB_URL, origin: 'kb' }])
    expect(noRef.find('[data-kb-image]').exists()).toBe(false)
  })

  it('alt 文案：title 存在 = 知识库图片：{title}；title 缺省回落「知识库图片」（无尾随分隔符）', () => {
    const withTitle = mountRow([{ url: KB_URL, origin: 'kb', title: '检索架构图' }])
    expect(withTitle.find('img').attributes('alt')).toBe('知识库图片：检索架构图')
    const noTitle = mountRow([{ url: KB_URL, origin: 'kb' }])
    expect(noTitle.find('img').attributes('alt')).toBe('知识库图片')
  })

  it('width/height 齐备 → aspect-ratio 预留布局（沿既有形态）；缺省不预留', () => {
    const sized = mountRow([{ url: KB_URL, origin: 'kb', width: 1200, height: 750 }])
    expect(sized.find('img').attributes('style')).toContain('aspect-ratio: 1200 / 750')
    const bare = mountRow([{ url: KB_URL, origin: 'kb' }])
    expect(bare.find('img').attributes('style')).toBeUndefined()
  })

  it('点击 KB 图 → emit open（携带原条目）——AnswerView 承接溯源下钻，组件不开外链', async () => {
    const item: TurnImageItem = { url: KB_URL, origin: 'kb', ref_no: 2, title: 't' }
    const w = mountRow([item])
    await w.find('button.img-card').trigger('click')
    expect(w.emitted('open')).toHaveLength(1)
    expect(w.emitted('open')![0]).toEqual([item])
  })

  it('加载失败（onerror）→ 该项渲染占位块（图标 + 图片不可用 + title），不隐藏、不触 toast', async () => {
    const w = mountRow([{ url: KB_URL, origin: 'kb', ref_no: 1, title: '损坏图' }])
    expect(mockedToast).not.toHaveBeenCalled()
    await w.find('img.img-el').trigger('error')
    const failed = w.find('[data-testid="kb-image-failed"]')
    expect(failed.exists()).toBe(true)
    expect(failed.text()).toContain('图片不可用')
    expect(failed.text()).toContain('损坏图')
    // 占位期间图片元素已移除（src 不再请求）
    expect(w.find('img.img-el').exists()).toBe(false)
    expect(mockedToast).not.toHaveBeenCalled()
  })

  it('KB 失败占位仍保留 data-kb-image 锚点（联动锚点不因失败消失）', async () => {
    const w = mountRow([{ url: KB_URL, origin: 'kb', ref_no: 5 }])
    await w.find('img.img-el').trigger('error')
    expect(w.find('[data-testid="kb-image-failed"][data-kb-image="5"]').exists()).toBe(true)
  })

  it('KB 条目非同源相对路径形态（http URL 误标 origin:kb）→ 守卫拦截不渲染', () => {
    const w = mountRow([{ url: 'https://evil.example.com/x.png', origin: 'kb', ref_no: 1 }])
    expect(w.findAll('button.img-card')).toHaveLength(0)
    expect(w.findAll('a.img-card')).toHaveLength(0)
  })
})
