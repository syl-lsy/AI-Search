/**
 * src/utils/guards.ts — 无类型边界产物的类型守卫（frontend-api.md §8.9③）
 *
 * 适用边界：localStorage 读值、JSON.parse、拦截器返回等 unknown 形态——
 * 一律先经本模块守卫收窄再使用；API 数据的具体形态收窄依赖 src/types/api.d.ts 镜像（§8.5）。
 */
import type { ArtifactBrief, ArtifactListItem, ChatModelKey, OnConflictStrategy } from '@/types/api'
import type { AppLocale } from '@/i18n'

/** §8.9③ 基础守卫：对象形态 */
export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

const APP_LOCALES: readonly AppLocale[] = ['zh-CN', 'en-US']

/** localStorage `ai-search.lang` 守卫（frontend-api.md §2） */
export function isAppLocale(value: unknown): value is AppLocale {
  return typeof value === 'string' && APP_LOCALES.some((l) => l === value)
}

const CHAT_MODEL_KEYS: readonly ChatModelKey[] = ['qwen', 'glm', 'deepseek']

/** localStorage `ai-search.model` 守卫（api.md §2.1 v1.7 枚举；运行时权威以 GET /models 为准） */
export function isChatModelKey(value: unknown): value is ChatModelKey {
  return typeof value === 'string' && CHAT_MODEL_KEYS.some((k) => k === value)
}

const ON_CONFLICT_STRATEGIES: readonly OnConflictStrategy[] = ['reject', 'enqueue', 'interrupt', 'rollback']

/** localStorage `ai-search.onConflict` 守卫（api.md §0 v1.4 枚举） */
export function isOnConflictStrategy(value: unknown): value is OnConflictStrategy {
  return typeof value === 'string' && ON_CONFLICT_STRATEGIES.some((s) => s === value)
}

/** 界面主题三档（frontend-api.md §2 v1.18 / REQ-054：ai-search.theme 取值） */
export type ThemePreference = 'light' | 'dark' | 'system'

const THEME_PREFERENCES: readonly ThemePreference[] = ['light', 'dark', 'system']

/** localStorage `ai-search.theme` 守卫（REQ-054：三档枚举，缺省 system） */
export function isThemePreference(value: unknown): value is ThemePreference {
  return typeof value === 'string' && THEME_PREFERENCES.some((t) => t === value)
}

/**
 * localStorage 布尔键读值守卫（`ai-search.incognito`）：仅接受字符串 'true'/'false'，
 * 其余（null/任意他值）返回 null = 无有效值，由调用方落默认值。
 */
export function parseStoredFlag(value: unknown): boolean | null {
  if (value === 'true') return true
  if (value === 'false') return false
  return null
}

/**
 * UUID v4 校验（api.md §0：ID 一律 UUID v4）。
 * frontend-api.md §8.3：路由参数 threadId 经 string 校验后才进 API 调用。
 */
const UUID_V4_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i

export function isUuid(value: unknown): value is string {
  return typeof value === 'string' && UUID_V4_RE.test(value)
}

/** 图片/链接协议白名单（frontend-api.md §2：渲染前校验 ^https?://） */
export function isHttpUrl(value: unknown): value is string {
  return typeof value === 'string' && /^https?:\/\//i.test(value)
}

/* ---------- REQ-024 产物面板（api.md §5.2 v1.36 冻结八键——消费面运行时防线） ---------- */

const ARTIFACT_TYPES: readonly ArtifactListItem['artifact_type'][] = ['report', 'code_output', 'file_gen']

/**
 * §5.2 产物列表条目守卫（artifactStore 消费面，沿 followups「非法静默丢弃」先例——§8.9⑥
 * 盲区口径的运行时防线）：八键逐字 + artifact_type 封闭枚举 + 两 id 过 isUuid（UUID v4，
 * api.md §0）；size_bytes 须有限数值。
 */
export function isArtifactListItem(value: unknown): value is ArtifactListItem {
  if (!isRecord(value)) return false
  return (
    isUuid(value.artifact_id) &&
    ARTIFACT_TYPES.some((t) => t === value.artifact_type) &&
    typeof value.filename === 'string' &&
    typeof value.size_bytes === 'number' &&
    Number.isFinite(value.size_bytes) &&
    typeof value.content_type === 'string' &&
    isUuid(value.turn_id) &&
    typeof value.created_at === 'string' &&
    typeof value.download_path === 'string'
  )
}

/** §5.2 响应 data 守卫（{total:number, items:array}——items 条目级校验由 isArtifactListItem 承担） */
export function isArtifactListData(value: unknown): value is { total: number; items: unknown[] } {
  return (
    isRecord(value) &&
    typeof value.total === 'number' &&
    Number.isFinite(value.total) &&
    Array.isArray(value.items)
  )
}

/**
 * M7 轮级生成文件条目守卫（frontend-api.md v1.56 §5 GeneratedFileZone / §8.5 v1.56 登记面；
 * api.d.ts:682 ArtifactBrief 镜像的运行时防线）：api.md §2.5/§7.2 v1.63 冻结五键——
 * artifact_id 过 isUuid（UUID v4，api.md §0）+ artifact_type 仅 'file_gen' + filename/content_type
 * 字符串 + size_bytes 有限数；与 §5.2 列表条目**不同构**（无 turn_id/created_at/download_path）。
 * 沿 isArtifactListItem「非法静默丢弃」先例（§8.9⑥ 盲区口径）。
 */
export function isArtifactBrief(value: unknown): value is ArtifactBrief {
  if (!isRecord(value)) return false
  return (
    isUuid(value.artifact_id) &&
    value.artifact_type === 'file_gen' &&
    typeof value.filename === 'string' &&
    typeof value.content_type === 'string' &&
    typeof value.size_bytes === 'number' &&
    Number.isFinite(value.size_bytes)
  )
}
