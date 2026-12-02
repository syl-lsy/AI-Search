/**
 * src/constants/imageAttach.ts — 附图双硬帽与 MIME 白名单常量（M4 批次 3 REQ-025，规格 §5）。
 *
 * 与后端契约同源（api.md §2.1 v1.49）：MIME 四值白名单 + 单张原始文件 ≤5MB（服务端解码后
 * 413002 同值闸的前置过滤）+ 每轮 ≤3 张（服务端 schema max_length=3 既有面）。
 */

/** 每轮附图硬帽（api.md §2.1 images max_length=3 同值） */
export const MAX_ATTACH_IMAGES = 3

/** 单张原始文件硬帽（5MB；压缩模块仅收敛 raster 编码体积，帽判定在原始文件面） */
export const MAX_ATTACH_BYTES = 5 * 1024 * 1024

/** MIME 四值白名单（api.md v1.49；与 file input accept、粘贴过滤、组件校验三处同源） */
export const ACCEPTED_IMAGE_MIME_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'] as const

export type AcceptedImageMime = (typeof ACCEPTED_IMAGE_MIME_TYPES)[number]

/** MIME 白名单判定（前端过滤唯一入口；file input accept 只是软引导） */
export function isAcceptedImageMime(type: string): type is AcceptedImageMime {
  return (ACCEPTED_IMAGE_MIME_TYPES as readonly string[]).includes(type)
}
