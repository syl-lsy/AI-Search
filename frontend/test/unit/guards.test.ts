import { describe, expect, it } from 'vitest'

import {
  isAppLocale,
  isArtifactBrief,
  isArtifactListItem,
  isArtifactListData,
  isChatModelKey,
  isOnConflictStrategy,
  isRecord,
  isUuid,
  parseStoredFlag,
} from '@/utils/guards'

describe('guards（§8.9③ 无类型边界守卫）', () => {
  it('isRecord：对象形态判定', () => {
    expect(isRecord({ a: 1 })).toBe(true)
    expect(isRecord(null)).toBe(false)
    expect(isRecord([1])).toBe(false)
    expect(isRecord('x')).toBe(false)
  })

  it('isAppLocale：仅接受 zh-CN/en-US', () => {
    expect(isAppLocale('zh-CN')).toBe(true)
    expect(isAppLocale('en-US')).toBe(true)
    expect(isAppLocale('fr-FR')).toBe(false)
    expect(isAppLocale(null)).toBe(false)
    expect(isAppLocale(42)).toBe(false)
  })

  it('isChatModelKey：仅接受 qwen/glm/deepseek（api.md §2.1 v1.7 枚举）', () => {
    expect(isChatModelKey('qwen')).toBe(true)
    expect(isChatModelKey('glm')).toBe(true)
    expect(isChatModelKey('deepseek')).toBe(true)
    expect(isChatModelKey('gpt')).toBe(false)
    expect(isChatModelKey('')).toBe(false)
  })

  it('isOnConflictStrategy：四策略枚举（api.md §0 v1.4）', () => {
    for (const s of ['reject', 'enqueue', 'interrupt', 'rollback'] as const) {
      expect(isOnConflictStrategy(s)).toBe(true)
    }
    expect(isOnConflictStrategy('fallback')).toBe(false)
    expect(isOnConflictStrategy(undefined)).toBe(false)
  })

  it('parseStoredFlag：仅接受字符串 true/false', () => {
    expect(parseStoredFlag('true')).toBe(true)
    expect(parseStoredFlag('false')).toBe(false)
    expect(parseStoredFlag('1')).toBeNull()
    expect(parseStoredFlag(null)).toBeNull()
  })

  it('isUuid：UUID v4（api.md §0；§8.3 threadId 进 API 前校验）', () => {
    expect(isUuid('7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f')).toBe(true)
    expect(isUuid('c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b')).toBe(true)
    expect(isUuid('7d2f0a1e-1c3b-9e5a-9d8f-0a1b2c3d4e5f')).toBe(false) // 非 v4 版本位
    expect(isUuid('not-a-uuid')).toBe(false)
    expect(isUuid(123)).toBe(false)
  })

  /* ---------- REQ-024 产物面板（api.md §5.2 v1.36 冻结八键——消费面运行时防线） ---------- */

  /** §5.2 冻结八键合法条目（artifact_id/turn_id 为 v4 版本位合法值） */
  const validArtifactItem = {
    artifact_id: 'b0af0001-0000-4000-8000-000000000001',
    artifact_type: 'report',
    filename: 'report_20261101_1614.md',
    size_bytes: 18342,
    content_type: 'text/markdown',
    turn_id: 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b',
    created_at: '2026-11-01T08:14:40Z',
    download_path: '/api/v1/threads/7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f/artifacts/b0af0001-0000-4000-8000-000000000001/download',
  }

  it('isArtifactListItem：§5.2 八键齐备合法条目通过（report / code_output 两枚举）', () => {
    expect(isArtifactListItem(validArtifactItem)).toBe(true)
    expect(isArtifactListItem({ ...validArtifactItem, artifact_type: 'code_output' })).toBe(true)
  })

  it('isArtifactListItem：八键任一缺失/类型漂移拒绝（artifact_type 非法枚举 / size 非数值 / id 非 UUID）', () => {
    for (const key of ['artifact_id', 'filename', 'size_bytes', 'content_type', 'turn_id', 'created_at', 'download_path'] as const) {
      const broken: Record<string, unknown> = { ...validArtifactItem }
      delete broken[key]
      expect(isArtifactListItem(broken), `缺键 ${key} 应拒绝`).toBe(false)
    }
    expect(isArtifactListItem({ ...validArtifactItem, artifact_type: 'image' })).toBe(false)
    expect(isArtifactListItem({ ...validArtifactItem, size_bytes: '18342' })).toBe(false)
    expect(isArtifactListItem({ ...validArtifactItem, artifact_id: 'not-a-uuid' })).toBe(false)
    expect(isArtifactListItem(null)).toBe(false)
    expect(isArtifactListItem('item')).toBe(false)
    expect(isArtifactListItem([validArtifactItem])).toBe(false)
  })

  it('isArtifactListItem：artifact_type 枚举扩 file_gen 接受（frontend-api.md v1.56 §8.5 / api.d.ts:665）', () => {
    expect(isArtifactListItem({ ...validArtifactItem, artifact_type: 'file_gen' })).toBe(true)
  })

  /* ---------- M7 轮级生成文件条目（api.md §2.5/§7.2 v1.63 冻结五键——消费面运行时防线） ---------- */

  /** ArtifactBrief 冻结五键合法条目（api.d.ts:682——仅 artifact_type=file_gen，与 §5.2 列表条目不同构） */
  const validFileGenBrief = {
    artifact_id: 'b0af0002-0000-4000-8000-000000000002',
    artifact_type: 'file_gen',
    filename: 'Python 环境安装指南.pdf',
    content_type: 'application/pdf',
    size_bytes: 128400,
  }

  it('isArtifactBrief：五键齐备且 artifact_type=file_gen 通过', () => {
    expect(isArtifactBrief(validFileGenBrief)).toBe(true)
  })

  it('isArtifactBrief：五键任一缺失/漂移拒绝（artifact_type 仅认 file_gen / size 非有限数 / id 非 UUID / 非对象形态）', () => {
    for (const key of ['artifact_id', 'artifact_type', 'filename', 'content_type', 'size_bytes'] as const) {
      const broken: Record<string, unknown> = { ...validFileGenBrief }
      delete broken[key]
      expect(isArtifactBrief(broken), `缺键 ${key} 应拒绝`).toBe(false)
    }
    // artifact_type 漂移：brief 形态只认 file_gen（report/code_output 属 §5.2 列表条目枚举，非 brief 形态）
    expect(isArtifactBrief({ ...validFileGenBrief, artifact_type: 'report' })).toBe(false)
    expect(isArtifactBrief({ ...validFileGenBrief, artifact_type: 'code_output' })).toBe(false)
    expect(isArtifactBrief({ ...validFileGenBrief, artifact_type: 'image' })).toBe(false)
    // size_bytes 畸形：字符串 / 非有限数（Infinity / NaN）
    expect(isArtifactBrief({ ...validFileGenBrief, size_bytes: '128400' })).toBe(false)
    expect(isArtifactBrief({ ...validFileGenBrief, size_bytes: Number.POSITIVE_INFINITY })).toBe(false)
    expect(isArtifactBrief({ ...validFileGenBrief, size_bytes: Number.NaN })).toBe(false)
    // artifact_id 非 UUID v4
    expect(isArtifactBrief({ ...validFileGenBrief, artifact_id: 'not-a-uuid' })).toBe(false)
    // 非对象形态
    expect(isArtifactBrief(null)).toBe(false)
    expect(isArtifactBrief('brief')).toBe(false)
    expect(isArtifactBrief([validFileGenBrief])).toBe(false)
  })

  it('isArtifactListData：§5.2 信封 data 形态 {total:number, items:array}', () => {
    expect(isArtifactListData({ total: 2, items: [validArtifactItem] })).toBe(true)
    expect(isArtifactListData({ total: 0, items: [] })).toBe(true)
    expect(isArtifactListData({ total: 1 })).toBe(false)
    expect(isArtifactListData({ items: [] })).toBe(false)
    expect(isArtifactListData({ total: '2', items: [] })).toBe(false)
    expect(isArtifactListData(null)).toBe(false)
  })
})
