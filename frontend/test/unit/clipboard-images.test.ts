/**
 * test/unit/clipboard-images.test.ts — extractImagesFromClipboard 纯函数（M4 批次 3 REQ-025，
 * 规格 §5 T5：clipboard 解析 / MIME 白名单过滤 / 3 张硬帽——零 DOM 依赖走 unit 直测）。
 *
 * 入参为 DataTransferItemList 的结构化投影（kind/type/getAsFile 三键鸭子类型）——jsdom 缺
 * ClipboardEvent/DataTransfer 全量实现，故以普通对象数组直测（与组件层伪造 clipboardData
 * 的路径解耦；规格 §5「无 DOM 依赖」口径）。
 */
import { describe, expect, it } from 'vitest'

import { ACCEPTED_IMAGE_MIME_TYPES, MAX_ATTACH_IMAGES } from '@/constants/imageAttach'
import { extractImagesFromClipboard } from '@/utils/clipboardImages'
import type { ClipboardItemLike } from '@/utils/clipboardImages'

function makeFile(name: string, type: string): File {
  return new File([new Uint8Array([1, 2, 3])], name, { type })
}

/** file 项（文件可为 null——DataTransferItem.getAsFile 对非文件载荷返回 null 的投影） */
function fileItem(file: File | null, type: string): ClipboardItemLike {
  return { kind: 'file', type, getAsFile: () => file }
}

/** 字符串项（文本粘贴；kind=string） */
function stringItem(type = 'text/plain'): ClipboardItemLike {
  return { kind: 'string', type, getAsFile: () => null }
}

describe('extractImagesFromClipboard（粘贴解析纯函数）', () => {
  it('MIME 四值白名单：image/png|jpeg|webp|gif 均提取（逐型单条目验证）', () => {
    for (const mime of ACCEPTED_IMAGE_MIME_TYPES) {
      const files = extractImagesFromClipboard([fileItem(makeFile('f', mime), mime)])
      expect(files).toHaveLength(1)
      expect(files[0]!.type).toBe(mime)
    }
    const files = extractImagesFromClipboard([
      fileItem(makeFile('a.png', 'image/png'), 'image/png'),
      fileItem(makeFile('b.jpg', 'image/jpeg'), 'image/jpeg'),
      fileItem(makeFile('c.webp', 'image/webp'), 'image/webp'),
    ])
    expect(files).toHaveLength(3)
    expect(files.map((f) => f.name)).toEqual(['a.png', 'b.jpg', 'c.webp'])
  })

  it('非图片 MIME 与字符串项过滤：text/html、text/plain、application/pdf 全忽略', () => {
    const files = extractImagesFromClipboard([
      stringItem(),
      fileItem(makeFile('page.html', 'text/html'), 'text/html'),
      fileItem(makeFile('doc.pdf', 'application/pdf'), 'application/pdf'),
      fileItem(makeFile('shot.png', 'image/png'), 'image/png'),
    ])
    expect(files).toHaveLength(1)
    expect(files[0]!.name).toBe('shot.png')
  })

  it('getAsFile()=null 的文件项跳过（非文件载荷不产出条目）', () => {
    const files = extractImagesFromClipboard([
      fileItem(null, 'image/png'),
      fileItem(makeFile('ok.png', 'image/png'), 'image/png'),
    ])
    expect(files).toHaveLength(1)
    expect(files[0]!.name).toBe('ok.png')
  })

  it('3 张硬帽：超过 3 张只取前 3（与 MAX_ATTACH_IMAGES 常量一致）', () => {
    expect(MAX_ATTACH_IMAGES).toBe(3)
    const files = extractImagesFromClipboard([
      fileItem(makeFile('1.png', 'image/png'), 'image/png'),
      fileItem(makeFile('2.png', 'image/png'), 'image/png'),
      fileItem(makeFile('3.png', 'image/png'), 'image/png'),
      fileItem(makeFile('4.png', 'image/png'), 'image/png'),
    ])
    expect(files).toHaveLength(3)
    expect(files.map((f) => f.name)).toEqual(['1.png', '2.png', '3.png'])
  })

  it('MIME 判定取 item.type（不读 file.type）：item.type 越界即过滤', () => {
    const files = extractImagesFromClipboard([
      fileItem(makeFile('x.png', 'image/png'), 'image/heic'),
    ])
    expect(files).toHaveLength(0)
  })

  it('空 items 返回空数组；白名单常量恰四值（api.md §2.1 v1.49 MIME 白名单）', () => {
    expect(extractImagesFromClipboard([])).toEqual([])
    expect([...ACCEPTED_IMAGE_MIME_TYPES]).toEqual([
      'image/png',
      'image/jpeg',
      'image/webp',
      'image/gif',
    ])
  })
})
