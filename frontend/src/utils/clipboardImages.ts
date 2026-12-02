/**
 * src/utils/clipboardImages.ts — 粘贴图片解析纯函数（M4 批次 3 REQ-025，规格 §5 T5）。
 *
 * 职责：clipboard items 结构化解析 / MIME 白名单过滤 / 3 张硬帽。零 DOM 依赖（入参为
 * DataTransferItem 的结构投影，jsdom unit 直测；组件层只负责事件接线与 toast）。
 * 3 张帽是本函数自身的上限——组件层再按「已附张数余量」做总量收口（两级帽，防超发）。
 */
import { MAX_ATTACH_IMAGES, isAcceptedImageMime } from '@/constants/imageAttach'

/** DataTransferItem 的结构投影（kind/type/getAsFile 三键；不入 DOM 类型依赖） */
export interface ClipboardItemLike {
  kind: string
  type: string
  getAsFile(): File | null
}

/**
 * 从 clipboard items 提取图片文件：kind=file ∧ type ∈ MIME 四值白名单 ∧ getAsFile() 非空，
 * 按条目序取前 MAX_ATTACH_IMAGES 张（纯函数、无副作用、无 DOM 访问）。
 */
export function extractImagesFromClipboard(items: ArrayLike<ClipboardItemLike>): File[] {
  const out: File[] = []
  for (let i = 0; i < items.length; i += 1) {
    const item = items[i]
    if (!item || item.kind !== 'file') continue
    if (!isAcceptedImageMime(item.type)) continue
    const file = item.getAsFile()
    if (file === null) continue
    out.push(file)
    if (out.length >= MAX_ATTACH_IMAGES) break
  }
  return out
}
