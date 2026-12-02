/**
 * test/unit/compress-image.test.ts — compressImage 压缩单模块（M4 批次 3 REQ-025，规格 §5 T5）。
 *
 * createImageBitmap/canvas 浏览器 API 隔离在 compressImage 单模块的 canvasOps 缝内——jsdom 31
 * 缺位（无位图解码/无 2D 上下文），unit 以 vi.spyOn 替换缝方法直测压缩编排逻辑；GIF 原样通道
 * 走 FileReader（jsdom 原生支持）真链路。
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { canvasOps, compressImage, dataUrlByteLength } from '@/utils/compressImage'

/** 与实现共享的算术口径：base64 段字节估算（floor(len*3/4) − padding） */
function b64Url(chars: number): string {
  return `data:image/jpeg;base64,${'A'.repeat(chars)}`
}

/** >1MB（1_400_000 个 base64 字符 ≈ 1_050_000 字节） */
const BIG = b64Url(1_400_000)
/** ~1023 字节（远低于 1MB 目标） */
const SMALL = b64Url(1364)

function makeBitmap(width = 4000, height = 2000): ImageBitmap {
  return { width, height, close: vi.fn() }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('compressImage（选择/粘贴即压缩 ≤1MB data URL）', () => {
  it('GIF 原样通道：FileReader 直出 data URL（canvas 重编码丢动画——GIF 不重编码，规格 §5）', async () => {
    // GIF8 头 + 尾迹字节；经 FileReader.readAsDataURL 真 jsdom 链路
    const bytes = new Uint8Array([0x47, 0x49, 0x46, 0x38, 0x39, 0x61, 1, 2, 3])
    const file = new File([bytes], 'anim.gif', { type: 'image/gif' })
    const bitmap = makeBitmap()
    const createSpy = vi.spyOn(canvasOps, 'createBitmap').mockResolvedValue(bitmap)
    const renderSpy = vi.spyOn(canvasOps, 'renderToDataUrl')

    const url = await compressImage(file)

    expect(url).toMatch(/^data:image\/gif;base64,/)
    // 字节保真：解码后与原文件逐字节一致
    const b64 = url.slice(url.indexOf(',') + 1)
    const decoded = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))
    expect([...decoded]).toEqual([...bytes])
    expect(createSpy).not.toHaveBeenCalled()
    expect(renderSpy).not.toHaveBeenCalled()
    expect(bitmap.close).not.toHaveBeenCalled()
  })

  it('位图通道达标即返回：首档渲染 ≤1MB 直接产出；bitmap.close 释放', async () => {
    const file = new File([new Uint8Array([9, 9, 9])], 'a.png', { type: 'image/png' })
    const bitmap = makeBitmap(4000, 2000)
    const createSpy = vi.spyOn(canvasOps, 'createBitmap').mockResolvedValue(bitmap)
    const renderSpy = vi
      .spyOn(canvasOps, 'renderToDataUrl')
      .mockReturnValue(SMALL)

    const url = await compressImage(file)

    expect(url).toBe(SMALL)
    expect(createSpy).toHaveBeenCalledWith(file)
    expect(renderSpy).toHaveBeenCalledTimes(1)
    expect(renderSpy).toHaveBeenCalledWith(bitmap, 4000, 2000, 0.9)
    expect(bitmap.close).toHaveBeenCalledTimes(1)
  })

  it('超 1MB 降采样重试：第二档宽高 ×0.8（4000×2000 → 3200×1600）后达标', async () => {
    const file = new File([new Uint8Array([7])], 'big.png', { type: 'image/png' })
    const bitmap = makeBitmap(4000, 2000)
    vi.spyOn(canvasOps, 'createBitmap').mockResolvedValue(bitmap)
    const renderSpy = vi
      .spyOn(canvasOps, 'renderToDataUrl')
      .mockReturnValueOnce(BIG)
      .mockReturnValueOnce(SMALL)

    const url = await compressImage(file)

    expect(url).toBe(SMALL)
    expect(renderSpy).toHaveBeenCalledTimes(2)
    expect(renderSpy).toHaveBeenNthCalledWith(2, bitmap, 3200, 1600, 0.75)
    expect(bitmap.close).toHaveBeenCalledTimes(1)
  })

  it('压缩地板兜底：各档均 >1MB 时返回首轮产物（不抛出、仍释放 bitmap）', async () => {
    const file = new File([new Uint8Array([7])], 'floor.png', { type: 'image/png' })
    const bitmap = makeBitmap()
    vi.spyOn(canvasOps, 'createBitmap').mockResolvedValue(bitmap)
    const renderSpy = vi
      .spyOn(canvasOps, 'renderToDataUrl')
      .mockReturnValue(BIG)

    const url = await compressImage(file)

    expect(url).toBe(BIG)
    expect(renderSpy).toHaveBeenCalledTimes(5)
    expect(bitmap.close).toHaveBeenCalledTimes(1)
  })

  it('dataUrlByteLength：base64 字节估算含 padding 修正（供 ≤1MB 判定）', () => {
    expect(dataUrlByteLength('data:image/jpeg;base64,')).toBe(0)
    // 4 个 base64 字符 = 3 字节
    expect(dataUrlByteLength(b64Url(4))).toBe(3)
    // 'AA==' → 1 字节（padding −2）
    expect(dataUrlByteLength('data:image/jpeg;base64,AA==')).toBe(1)
    // 'AAA=' → 2 字节（padding −1）
    expect(dataUrlByteLength('data:image/jpeg;base64,AAA=')).toBe(2)
    expect(dataUrlByteLength(BIG)).toBeGreaterThan(1024 * 1024)
    expect(dataUrlByteLength(SMALL)).toBeLessThanOrEqual(1024 * 1024)
  })
})
