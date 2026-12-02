/**
 * src/utils/compressImage.ts — 选择/粘贴图片即时压缩单模块（M4 批次 3 REQ-025，规格 §5 T5）。
 *
 * 裁定（T5——替代第一轮 F17 blob URL 方案）：jsdom 31 缺 createObjectURL/DataTransfer 全量
 * 实现且 store 持有 ≤3 张×≤1MB 压缩 data URL 可接受——选择/粘贴时即 createImageBitmap+canvas
 * 压至 ≤1MB 产出 data URL，直接用于预览+提交（无 base64 常驻原始图风险；请求体 3×1MB≈4MB
 * base64≈5.3MB JSON，远低于 3×5MB 上限，规格 §9-4）。
 *
 * createImageBitmap/canvas 浏览器 API 全部隔离在本模块 canvasOps 缝内（组件层测试 vi.mock
 * 整模块固定小 data URL，零 jsdom 缺失 API 依赖；unit 以 vi.spyOn 替换缝方法直测编排）。
 * GIF 保持原样走 FileReader data URL（canvas 重编码丢动画；≤5MB 由组件层原始文件面硬帽与
 * 服务端 5MB 解码闸双兜底）。
 */

/** 单张压缩目标（≤1MB data URL；规格 §5 F16） */
const TARGET_BYTES = 1024 * 1024

/** JPEG 重编码质量降档序列（首档 0.9 起逐档降） */
const QUALITY_STEPS: readonly number[] = [0.9, 0.75, 0.6, 0.45, 0.3]

/** 每档未达标后的降采样系数与最小边地板 */
const SCALE_FACTOR = 0.8
const MIN_DIMENSION = 64

/**
 * canvasOps —— 浏览器位图 API 缝（createImageBitmap/canvas 收敛于此；测试以 vi.spyOn
 * 替换，生产路径零分支开销）。
 */
export const canvasOps = {
  createBitmap(file: Blob): Promise<ImageBitmap> {
    return createImageBitmap(file)
  },
  renderToDataUrl(bitmap: ImageBitmap, width: number, height: number, quality: number): string {
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const ctx = canvas.getContext('2d')
    if (ctx === null) throw new Error('canvas 2d context unavailable')
    ctx.drawImage(bitmap, 0, 0, width, height)
    return canvas.toDataURL('image/jpeg', quality)
  },
}

/** data URL 的 base64 段字节估算：floor(len*3/4) − padding（≤1MB 判定口径） */
export function dataUrlByteLength(dataUrl: string): number {
  const comma = dataUrl.indexOf(',')
  if (comma < 0) return 0
  const b64 = dataUrl.slice(comma + 1)
  const bytes = Math.floor((b64.length * 3) / 4)
  const padding = b64.endsWith('==') ? 2 : b64.endsWith('=') ? 1 : 0
  return bytes - padding
}

/** File → data URL（GIF 原样通道；jsdom/浏览器均有 FileReader） */
function fileToDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '')
    reader.onerror = () => reject(reader.error ?? new Error('readAsDataURL failed'))
    reader.readAsDataURL(file)
  })
}

/**
 * 压缩一张图片为 ≤1MB data URL（JPEG 重编码逐档降质+降采样；GIF 原样直出）。
 * 各档均未达标时返回首轮产物兜底（不抛出——压缩是尽力收敛面，不阻断附图主链路）。
 */
export async function compressImage(file: File): Promise<string> {
  if (file.type === 'image/gif') return fileToDataUrl(file)
  const bitmap = await canvasOps.createBitmap(file)
  try {
    let width = Math.max(MIN_DIMENSION, bitmap.width)
    let height = Math.max(MIN_DIMENSION, bitmap.height)
    let fallback = ''
    for (const quality of QUALITY_STEPS) {
      const url = canvasOps.renderToDataUrl(bitmap, width, height, quality)
      if (fallback === '') fallback = url
      if (dataUrlByteLength(url) <= TARGET_BYTES) return url
      width = Math.max(MIN_DIMENSION, Math.round(width * SCALE_FACTOR))
      height = Math.max(MIN_DIMENSION, Math.round(height * SCALE_FACTOR))
    }
    return fallback
  } finally {
    bitmap.close()
  }
}
