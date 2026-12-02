/**
 * test/component/search-card-attach.test.ts — SearchCard 附图双入口 + 缩略条（M4 批次 3
 * REQ-025，规格 §5：attach 启用/hidden file input/paste 监听/缩略条 data-testid="attach-thumb"/
 * 双硬帽 toast）。
 *
 * jsdom 31 缺 DataTransfer/ClipboardEvent 全量实现——paste 用例以 defineProperty 伪造
 * clipboardData（规格 §5 明写）；compressImage 模块 vi.mock 固定小 data URL（组件测试零
 * jsdom 缺失 API 依赖）。
 */
import { createPinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import SearchCard from '@/components/search/SearchCard.vue'
import { toast } from '@/composables/toast'
import { i18n } from '@/i18n'
import { compressImage } from '@/utils/compressImage'

vi.mock('@/utils/compressImage', () => ({
  compressImage: vi.fn(async (file: File) => `data:image/jpeg;base64,FAKE_${file.name}`),
}))

vi.mock('@/composables/toast', () => ({
  toast: vi.fn(),
}))

const mockedToast = vi.mocked(toast)
const mockedCompress = vi.mocked(compressImage)

function makeFile(name: string, type: string, sizeBytes: number): File {
  return new File([new Uint8Array(sizeBytes)], name, { type })
}

/** 伪造 clipboard items 条目（DataTransferItem 结构投影） */
function fileItem(file: File | null, type: string) {
  return { kind: 'file', type, getAsFile: () => file }
}

function textItem() {
  return { kind: 'string', type: 'text/plain', getAsFile: () => null }
}

/** 派发伪造 clipboardData 的 paste 事件（jsdom ClipboardEvent 构造器不带 clipboardData） */
async function dispatchPaste(w: ReturnType<typeof mountCard>, items: unknown[]): Promise<Event> {
  const ta = w.find('textarea').element
  const event = new Event('paste', { bubbles: true, cancelable: true })
  Object.defineProperty(event, 'clipboardData', { value: { items } })
  ta.dispatchEvent(event)
  await flushPromises()
  return event
}

function mountCard(props: { images?: string[] } = {}) {
  return mount(SearchCard, {
    props: {
      modelValue: '',
      mode: 'fast',
      placeholder: '问任何事情…',
      ...props,
    },
    global: { plugins: [createPinia(), i18n] },
  })
}

function lastEmittedImages(w: ReturnType<typeof mountCard>): string[] | undefined {
  const emitted = w.emitted('update:images')
  if (!emitted) return undefined
  return emitted.at(-1)![0] as string[]
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('SearchCard 附图双入口（M4 批次 3 启用）', () => {
  it('attach 按钮启用（无 disabled 占位）+ hidden file input（accept 四值 + multiple）', () => {
    const w = mountCard()
    const btn = w.find('[data-testid="attach-btn"]')
    expect(btn.exists()).toBe(true)
    expect(btn.attributes('disabled')).toBeUndefined()
    const input = w.find('[data-testid="attach-input"]')
    expect(input.exists()).toBe(true)
    expect(input.attributes('accept')).toBe('image/png,image/jpeg,image/webp,image/gif')
    expect(input.attributes('multiple')).toBeDefined()
  })

  it('文件选择 → 压缩并入 → update:images 上抛；input.value 复位可重选', async () => {
    const w = mountCard()
    const input = w.find('[data-testid="attach-input"]')
    const file = makeFile('a.png', 'image/png', 100)
    Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
    await input.trigger('change')
    expect(mockedCompress).toHaveBeenCalledWith(file)
    expect(lastEmittedImages(w)).toEqual(['data:image/jpeg;base64,FAKE_a.png'])
    // 复位：change 后 value=''（同一文件可再次选择）
    expect((input.element as HTMLInputElement).value).toBe('')
  })

  it('粘贴带图 → 阻止默认插入 + 压缩并入（defineProperty 伪造 clipboardData）', async () => {
    const w = mountCard()
    const event = await dispatchPaste(w, [
      textItem(),
      fileItem(makeFile('shot.png', 'image/png', 10), 'image/png'),
    ])
    expect(event.defaultPrevented).toBe(true)
    expect(mockedCompress).toHaveBeenCalledTimes(1)
    expect(lastEmittedImages(w)).toEqual(['data:image/jpeg;base64,FAKE_shot.png'])
  })

  it('纯文本粘贴零拦截：不 preventDefault、不压缩、无 update:images', async () => {
    const w = mountCard()
    const event = await dispatchPaste(w, [textItem()])
    expect(event.defaultPrevented).toBe(false)
    expect(mockedCompress).not.toHaveBeenCalled()
    expect(w.emitted('update:images')).toBeUndefined()
  })

  it('MIME 越界（image/heic）→ vision.unsupportedType toast、不入列', async () => {
    const w = mountCard()
    const input = w.find('[data-testid="attach-input"]')
    Object.defineProperty(input.element, 'files', {
      value: [makeFile('x.heic', 'image/heic', 10)],
      configurable: true,
    })
    await input.trigger('change')
    expect(mockedToast).toHaveBeenCalledWith(i18n.global.t('vision.unsupportedType'))
    expect(w.emitted('update:images')).toBeUndefined()
    expect(mockedCompress).not.toHaveBeenCalled()
  })

  it('单张 >5MB → vision.tooLarge toast、不入列（原始文件面双硬帽之一）', async () => {
    const w = mountCard()
    const input = w.find('[data-testid="attach-input"]')
    Object.defineProperty(input.element, 'files', {
      value: [makeFile('big.png', 'image/png', 5 * 1024 * 1024 + 1)],
      configurable: true,
    })
    await input.trigger('change')
    expect(mockedToast).toHaveBeenCalledWith(i18n.global.t('vision.tooLarge'))
    expect(w.emitted('update:images')).toBeUndefined()
    expect(mockedCompress).not.toHaveBeenCalled()
  })

  it('3 张硬帽：已有 3 张再选 1 张 → vision.maxCount toast、列表不变', async () => {
    const seeded = ['data:image/png;base64,1', 'data:image/png;base64,2', 'data:image/png;base64,3']
    const w = mountCard({ images: [...seeded] })
    const input = w.find('[data-testid="attach-input"]')
    Object.defineProperty(input.element, 'files', {
      value: [makeFile('4.png', 'image/png', 10)],
      configurable: true,
    })
    await input.trigger('change')
    expect(mockedToast).toHaveBeenCalledWith(i18n.global.t('vision.maxCount'))
    expect(w.emitted('update:images')).toBeUndefined()
  })

  it('余量不足：已有 2 张再选 2 张 → 只并入 1 张 + vision.maxCount toast', async () => {
    const w = mountCard({ images: ['data:image/png;base64,1', 'data:image/png;base64,2'] })
    const input = w.find('[data-testid="attach-input"]')
    Object.defineProperty(input.element, 'files', {
      value: [makeFile('3.png', 'image/png', 10), makeFile('4.png', 'image/png', 10)],
      configurable: true,
    })
    await input.trigger('change')
    expect(mockedToast).toHaveBeenCalledWith(i18n.global.t('vision.maxCount'))
    expect(lastEmittedImages(w)).toEqual([
      'data:image/png;base64,1',
      'data:image/png;base64,2',
      'data:image/jpeg;base64,FAKE_3.png',
    ])
  })
})

describe('SearchCard 附图缩略条（预览源=压缩后 data URL；预览可移除）', () => {
  it('images 非空渲染缩略条：逐张 data-testid="attach-thumb"，img 预览源=props 值', () => {
    const w = mountCard({ images: ['data:image/png;base64,1', 'data:image/png;base64,2'] })
    const thumbs = w.findAll('[data-testid="attach-thumb"]')
    expect(thumbs).toHaveLength(2)
    expect(thumbs[0]!.find('img').attributes('src')).toBe('data:image/png;base64,1')
    expect(thumbs[1]!.find('img').attributes('src')).toBe('data:image/png;base64,2')
  })

  it('移除：点击缩略条删除钮 → update:images 少一张（其余保序）', async () => {
    const w = mountCard({ images: ['data:image/png;base64,1', 'data:image/png;base64,2'] })
    await w.findAll('[data-testid="attach-remove"]')[1]!.trigger('click')
    expect(lastEmittedImages(w)).toEqual(['data:image/png;base64,1'])
  })

  it('images 缺省（父级未启用 v-model:images）：无缩略条、组件其余面正常', () => {
    const w = mountCard()
    expect(w.find('[data-testid="attach-thumb"]').exists()).toBe(false)
    expect(w.find('textarea').exists()).toBe(true)
  })
})
