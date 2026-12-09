/**
 * test/unit/kb-image-url.test.ts — kbImageUrl/isKbImageUrl 纯函数（KB 图片管线批 4）。
 *
 * 契约口径（frontend-api.md §4 kbStore 行 v1.54 / §8.4 第 4 条）：
 *   - kbImageUrl(imageId) = `/api/v1/kb/images/{image_id}` 同源相对路径（零网络纯函数）；
 *   - `/api/v1/kb/images/` 字面量只允许出现在 src/api/kb.ts（组件与 store 禁散写）；
 *   - isKbImageUrl = KB 分支协议面守卫：仅放行同源相对路径形态（web 分支 isHttpUrl 白名单
 *     不适用相对路径——§3 images 行 v1.54 KB 分支与 web 分支二分）。
 */
import { describe, expect, it } from 'vitest'

import { isKbImageUrl, kbImageUrl } from '@/api/kb'

describe('kbImageUrl — URL 构造纯函数（frontend-api §4 v1.54）', () => {
  it('imageId → /api/v1/kb/images/{image_id} 同源相对路径', () => {
    expect(kbImageUrl('a1b2c3d4-0000-4000-8000-000000000001')).toBe(
      '/api/v1/kb/images/a1b2c3d4-0000-4000-8000-000000000001',
    )
  })

  it('零网络纯函数：同参幂等（重复调用结果逐字节一致）', () => {
    const a = kbImageUrl('img-1')
    const b = kbImageUrl('img-1')
    expect(a).toBe(b)
  })
})

describe('isKbImageUrl — KB 图同源相对路径守卫（§3 KB 分支协议面）', () => {
  it('放行 /api/v1/kb/images/{image_id} 形态', () => {
    expect(isKbImageUrl('/api/v1/kb/images/a1b2c3d4-0000-4000-8000-000000000001')).toBe(true)
  })

  it('拒绝 http(s) 绝对 URL（KB 分支不收外链——web 分支协议面）', () => {
    expect(isKbImageUrl('https://example.com/a.png')).toBe(false)
    expect(isKbImageUrl('http://example.com/a.png')).toBe(false)
  })

  it('拒绝危险 scheme 与非图片端点相对路径（防白名单外同源路径作 src）', () => {
    expect(isKbImageUrl('javascript:alert(1)')).toBe(false)
    expect(isKbImageUrl('data:text/html;base64,xxx')).toBe(false)
    expect(isKbImageUrl('/api/v1/kb/documents/xxx')).toBe(false)
    expect(isKbImageUrl('/api/v1/kb/images/')).toBe(false)
    expect(isKbImageUrl('')).toBe(false)
  })

  it('拒绝带查询串/锚点/空白/二次斜杠注入的形态（守卫从紧）', () => {
    expect(isKbImageUrl('/api/v1/kb/images/x?download=1')).toBe(false)
    expect(isKbImageUrl('/api/v1/kb/images/x#frag')).toBe(false)
    expect(isKbImageUrl('/api/v1/kb/images/a b.png')).toBe(false)
    expect(isKbImageUrl('/api/v1/kb/images/a/../../documents/b')).toBe(false)
  })

  it('拒绝 ".." 路径段（traversal 形态——后端 uuid.UUID 校验同口径必拒；评审 P3 守卫收紧前置拦截）', () => {
    expect(isKbImageUrl('/api/v1/kb/images/..')).toBe(false)
  })
})
