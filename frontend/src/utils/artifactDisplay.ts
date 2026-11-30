/**
 * src/utils/artifactDisplay.ts — 产物面板展示投影纯函数（REQ-024/A11，api.md §5.2/§5.3；
 * frontend-api.md §5 ArtifactPanel 行消费面）。
 *
 * 三件：
 *   - formatBytes：列表行「大小」人类可读（1024 基；B 段整数直出、KB 起一位小数、
 *     ≥100 整数化防列宽溢出；非法值 em dash 占位零抛错）；
 *   - formatArtifactTime：created_at（§5.2 IsoTimestamp）→ 本地时区 `YYYY-MM-DD HH:mm`
 *     （非法时间戳 → 空串，渲染侧条件隐藏不显示 Invalid Date）；
 *   - isArtifactDownloadPath：download_path 形态守卫——api.md §5.3 下载端点线形，
 *     AnswerActions.vue:91 DOWNLOAD_PATH_PATTERN 同款正则（先例口径：只允许
 *     /api/v1/threads/{id}/artifacts/{id}/download 形态；javascript: 伪协议/协议相对/
 *     非 /api/ 路径等契约回归一律拒绝，锚点不渲染）。
 */

/** §5.3 下载端点线形（AnswerActions.vue:91 同款——thread_id / artifact_id 各一段 36 字符） */
const ARTIFACT_DOWNLOAD_PATH_PATTERN =
  /^\/api\/v1\/threads\/[0-9a-f-]{36}\/artifacts\/[0-9a-f-]{36}\/download$/

export function isArtifactDownloadPath(value: string): boolean {
  return ARTIFACT_DOWNLOAD_PATH_PATTERN.test(value)
}

/** 单位阶梯（1024 基；封顶 TB——更大值数值原样放大不再升单位） */
const SIZE_UNITS = ['KB', 'MB', 'GB', 'TB'] as const

/** 非法字节数占位符（负数/NaN/Infinity——渲染侧零抛错） */
const SIZE_INVALID_PLACEHOLDER = '—'

export function formatBytes(sizeBytes: number): string {
  if (!Number.isFinite(sizeBytes) || sizeBytes < 0) return SIZE_INVALID_PLACEHOLDER
  if (sizeBytes < 1024) return `${sizeBytes} B`
  let value = sizeBytes
  let unitIdx = -1
  while (value >= 1024 && unitIdx < SIZE_UNITS.length - 1) {
    value /= 1024
    unitIdx += 1
  }
  // ≥100 整数化（150 KB 而非 150.0 KB）；其余一位小数（17.9 KB）
  const text = value >= 100 ? String(Math.round(value)) : value.toFixed(1)
  return `${text} ${SIZE_UNITS[unitIdx]}`
}

function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

export function formatArtifactTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}
