/**
 * test/unit/artifact-display.test.ts — 产物面板展示投影纯函数（REQ-024/A11，api.md §5.2/§5.3）。
 *
 * 覆盖三件（ask ④ unit 面「url 校验、字节格式化」+ 时间列）：
 *   - formatBytes：字节人类可读（1024 基，B 整数 / KB 起一位小数；非法值 em dash 占位）；
 *   - formatArtifactTime：created_at（§5.2 IsoTimestamp）→ 本地时区 `YYYY-MM-DD HH:mm`；
 *   - isArtifactDownloadPath：download_path 形态守卫（api.md §5.3 下载端点线形——
 *     AnswerActions.vue:91 DOWNLOAD_PATH_PATTERN 同款正则，§5.2 条目消费面运行时防线）。
 */
import { describe, expect, it } from 'vitest'

import { formatArtifactTime, formatBytes, isArtifactDownloadPath } from '@/utils/artifactDisplay'

describe('formatBytes（REQ-024 列表行「大小」人类可读）', () => {
  it('B 段整数直出（< 1024）', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(1)).toBe('1 B')
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(1023)).toBe('1023 B')
  })

  it('KB/MB/GB 段 1024 基、一位小数（api.md §5.2 示例值 18342 → 17.9 KB）', () => {
    expect(formatBytes(1024)).toBe('1.0 KB')
    expect(formatBytes(18342)).toBe('17.9 KB')
    expect(formatBytes(45210)).toBe('44.2 KB')
    expect(formatBytes(1048576)).toBe('1.0 MB')
    expect(formatBytes(5767168)).toBe('5.5 MB')
    expect(formatBytes(1610612736)).toBe('1.5 GB')
  })

  it('超大值封顶 TB、≥100 时整数化（避免三整数位+小数溢出列宽）', () => {
    expect(formatBytes(1024 ** 4)).toBe('1.0 TB')
    // units 枚举封顶 TB——更大值不再升单位，数值原样放大（5000 TB）
    expect(formatBytes(5000 * 1024 ** 4)).toBe('5000 TB')
    expect(formatBytes(150 * 1024)).toBe('150 KB')
    expect(formatBytes(2048 * 1024)).toBe('2.0 MB')
  })

  it('非法值（负数/NaN/Infinity）→ em dash 占位（渲染侧零抛错）', () => {
    expect(formatBytes(-1)).toBe('—')
    expect(formatBytes(Number.NaN)).toBe('—')
    expect(formatBytes(Number.POSITIVE_INFINITY)).toBe('—')
  })
})

describe('formatArtifactTime（REQ-024 列表行「生成时间」，本地时区）', () => {
  it('合法 ISO → 本地时区 YYYY-MM-DD HH:mm（补零两位）', () => {
    // 以本地组件构造同一时刻，双端取同一 Date getter——断言格式/补零，不钉时区
    const d = new Date(2026, 10, 1, 8, 14, 40) // 2026-11-01 08:14:40 本地
    expect(formatArtifactTime(d.toISOString())).toBe('2026-11-01 08:14')
    const d2 = new Date(2026, 0, 5, 3, 5) // 2026-01-05 03:05 本地（月/日/时/分全部补零）
    expect(formatArtifactTime(d2.toISOString())).toBe('2026-01-05 03:05')
  })

  it('非法时间戳 → 空串（渲染侧条件隐藏，不显示 Invalid Date）', () => {
    expect(formatArtifactTime('not-a-timestamp')).toBe('')
    expect(formatArtifactTime('')).toBe('')
  })
})

describe('isArtifactDownloadPath（api.md §5.3 线形——AnswerActions.vue:91 DOWNLOAD_PATH_PATTERN 同款）', () => {
  const THREAD = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'
  const ARTIFACT = 'b0af0001-0000-4000-8000-000000000001'

  it('合法形态（/api/v1/threads/{36}/artifacts/{36}/download）通过', () => {
    expect(isArtifactDownloadPath(`/api/v1/threads/${THREAD}/artifacts/${ARTIFACT}/download`)).toBe(true)
    expect(
      isArtifactDownloadPath('/api/v1/threads/7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f/artifacts/b0af0001-0000-4000-8000-000000000001/download'),
    ).toBe(true)
  })

  it('契约回归形态拒绝（javascript: 伪协议 / 协议相对 / 非 /api/ 路径 / 段数错 / 多余后缀）', () => {
    expect(isArtifactDownloadPath('javascript:alert(1)')).toBe(false)
    expect(isArtifactDownloadPath('//evil.host/api/v1/threads/x/artifacts/y/download')).toBe(false)
    expect(isArtifactDownloadPath('https://evil.host/api/v1/threads/x/artifacts/y/download')).toBe(false)
    expect(isArtifactDownloadPath(`/api/v1/threads/${THREAD}/artifacts/${ARTIFACT}`)).toBe(false)
    expect(isArtifactDownloadPath(`/api/v1/threads/${THREAD}/artifacts/${ARTIFACT}/download/extra`)).toBe(false)
    expect(isArtifactDownloadPath(`/api/v2/threads/${THREAD}/artifacts/${ARTIFACT}/download`)).toBe(false)
    expect(isArtifactDownloadPath(`/api/v1/sources/${ARTIFACT}/snapshot`)).toBe(false)
    expect(isArtifactDownloadPath('')).toBe(false)
  })
})
