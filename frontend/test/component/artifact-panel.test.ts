/**
 * test/component/artifact-panel.test.ts — ArtifactPanel 组件层（REQ-024/A11，api.md §5.2/§5.3；
 * frontend-api.md §5 ArtifactPanel 行消费面；PRD REQ-024「产物对前端只读」）。
 *
 * 覆盖（ask ④ component 面）：
 *   - 渲染行：文件名 + 大小（人类可读）+ 生成时间 + 类型徽标（report / code_output 区分，
 *     tokens 徽标先例 badge-accent / badge-outline）；
 *   - 空不渲染（非空壳）：has_artifacts=false 或 items 空 → 整块不渲染（A11 第二条 GWT）；
 *   - 展开折叠：默认收起、头钮 aria-expanded/aria-controls 切换（沿 Timeline 先例）；
 *   - 下载 href 断言：download_path 原样锚点；非法形态行降级为纯文本（锚点不渲染）；
 *   - 零上传控件锁：组件内零 input[type=file]、零「上传/删除/重命名」语义钮（REQ-024 只读约束）；
 *   - i18n：zh/en 双词条面。
 */
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it } from 'vitest'

import ArtifactPanel from '@/components/answer/ArtifactPanel.vue'
import { i18n } from '@/i18n'
import { useArtifactStore } from '@/stores/artifact'
import type { ArtifactListItem } from '@/types/api'

const THREAD_A = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'

function item(partial: Partial<ArtifactListItem>): ArtifactListItem {
  return {
    artifact_id: 'b0af0001-0000-4000-8000-000000000001',
    artifact_type: 'report',
    filename: 'report_20261101_1614.md',
    size_bytes: 18342,
    content_type: 'text/markdown',
    turn_id: 'c31b9d74-2a41-4f6e-b3c2-5d6e7f809a1b',
    created_at: '2026-11-01T08:14:40Z',
    download_path: `/api/v1/threads/${THREAD_A}/artifacts/b0af0001-0000-4000-8000-000000000001/download`,
    ...partial,
  }
}

const codeOutputRow = item({
  artifact_id: '1f9e0002-0000-4000-8000-000000000002',
  artifact_type: 'code_output',
  filename: 'artifacts/trend.png',
  size_bytes: 45210,
  content_type: 'image/png',
  created_at: '2026-11-01T08:14:12Z',
  download_path: `/api/v1/threads/${THREAD_A}/artifacts/1f9e0002-0000-4000-8000-000000000002/download`,
})

function mountPanel() {
  return mount(ArtifactPanel, { global: { plugins: [i18n] } })
}

function seedStore(items: ArtifactListItem[], opts: { hasArtifacts?: boolean; threadId?: string } = {}) {
  const store = useArtifactStore()
  // 门控直落不走 syncThread(tid, true)——syncThread 会 fire-and-forget 真实拉取（组件渲染面
  // 测试零网络）；拉取/守卫语义归 integration 层 artifact-store.test.ts
  store.threadId = opts.threadId ?? THREAD_A
  store.hasArtifacts = opts.hasArtifacts ?? true
  // 直接投影 items
  store.items = items
  store.total = items.length
  store.loaded = true
  return store
}

beforeEach(() => {
  setActivePinia(createPinia())
  i18n.global.locale.value = 'zh-CN'
})

describe('ArtifactPanel：非空壳门控（A11 第二条 GWT——has_artifacts=false 或 items 空整块不渲染）', () => {
  it('纯 fast 线程（has_artifacts=false）→ 零渲染（面板根节点不存在，非空壳占位）', () => {
    seedStore([], { hasArtifacts: false })
    const w = mountPanel()
    expect(w.find('[data-testid="artifact-panel"]').exists()).toBe(false)
    expect(w.text()).toBe('')
  })

  it('has_artifacts=true 但 items 空 → 零渲染（无「产物 0」占位）', () => {
    seedStore([])
    const w = mountPanel()
    expect(w.find('[data-testid="artifact-panel"]').exists()).toBe(false)
  })

  it('陈旧态防御：has_artifacts=false 但 items 残留 → 仍零渲染', () => {
    seedStore([item({})], { hasArtifacts: false })
    const w = mountPanel()
    expect(w.find('[data-testid="artifact-panel"]').exists()).toBe(false)
  })
})

describe('ArtifactPanel：列表行渲染与展开折叠（沿 Timeline 先例）', () => {
  it('默认收起：头钮在场（产物 · 计数）、aria-expanded=false、行不可见；点击展开（GWT「展开产物列表」）', async () => {
    seedStore([item({}), codeOutputRow])
    const w = mountPanel()
    const toggle = w.find('[data-testid="artifact-panel-toggle"]')
    expect(toggle.exists()).toBe(true)
    expect(toggle.text()).toContain('产物')
    expect(toggle.text()).toContain('2')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    // aria-controls 指向 body id（头钮侧）；body 默认收起不可见（v-show），行存在但隐藏
    expect(toggle.attributes('aria-controls')).toBe(w.find('[data-testid="artifact-panel-body"]').attributes('id'))
    // 收起态走内联 style 直判：isVisible() 依赖 getComputedStyle 计算值（jsdom 不做样式级联，
    // display 计算值恒非 'none'），对 v-show 的 style="display: none;" 误报 true
    const bodyEl = w.find('[data-testid="artifact-panel-body"]').element as HTMLElement
    expect(bodyEl.style.display).toBe('none')
    expect(w.findAll('[data-testid="artifact-row"]').length).toBe(2)

    await toggle.trigger('click')
    expect(w.find('[data-testid="artifact-panel-toggle"]').attributes('aria-expanded')).toBe('true')
    expect(w.find('[data-testid="artifact-panel-body"]').isVisible()).toBe(true)
  })

  it('行内容四件：文件名 + 大小人类可读 + 生成时间 + 类型徽标（report/code_output 徽标类区分）', async () => {
    seedStore([item({}), codeOutputRow])
    const w = mountPanel()
    await w.find('[data-testid="artifact-panel-toggle"]').trigger('click')
    const rows = w.findAll('[data-testid="artifact-row"]')
    expect(rows).toHaveLength(2)

    expect(rows[0]!.text()).toContain('report_20261101_1614.md')
    expect(rows[0]!.find('[data-testid="artifact-size"]').text()).toBe('17.9 KB')
    expect(rows[0]!.find('[data-testid="artifact-time"]').text()).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/)
    const reportBadge = rows[0]!.find('[data-testid="artifact-type"]')
    expect(reportBadge.text()).toBe('报告')
    expect(reportBadge.classes()).toContain('badge-accent')

    expect(rows[1]!.text()).toContain('artifacts/trend.png')
    expect(rows[1]!.find('[data-testid="artifact-size"]').text()).toBe('44.2 KB')
    const codeBadge = rows[1]!.find('[data-testid="artifact-type"]')
    expect(codeBadge.text()).toBe('代码输出')
    expect(codeBadge.classes()).toContain('badge-outline')
  })

  it('i18n en：类型徽标与标题词条切换（zh/en 双侧）', async () => {
    seedStore([item({}), codeOutputRow])
    i18n.global.locale.value = 'en-US'
    const w = mountPanel()
    const toggle = w.find('[data-testid="artifact-panel-toggle"]')
    expect(toggle.text()).toContain('Artifacts')
    await toggle.trigger('click')
    const rows = w.findAll('[data-testid="artifact-row"]')
    expect(rows[0]!.find('[data-testid="artifact-type"]').text()).toBe('Report')
    expect(rows[1]!.find('[data-testid="artifact-type"]').text()).toBe('Code output')
  })
})

describe('ArtifactPanel：下载锚点（download_path 原样——api.md §5.3）', () => {
  it('合法形态：行主链接 href = download_path 原样（同源相对路径，零改写零拼接）', async () => {
    seedStore([item({}), codeOutputRow])
    const w = mountPanel()
    await w.find('[data-testid="artifact-panel-toggle"]').trigger('click')
    const anchors = w.findAll('[data-testid="artifact-download"]')
    expect(anchors).toHaveLength(2)
    expect(anchors[0]!.attributes('href')).toBe(
      `/api/v1/threads/${THREAD_A}/artifacts/b0af0001-0000-4000-8000-000000000001/download`,
    )
    expect(anchors[1]!.attributes('href')).toBe(
      `/api/v1/threads/${THREAD_A}/artifacts/1f9e0002-0000-4000-8000-000000000002/download`,
    )
  })

  it('非法形态（契约回归）：该行降级纯文本文件名，锚点不渲染（运行时防线——不产出可点 href）', async () => {
    seedStore([
      item({ download_path: 'javascript:alert(1)' }),
      item({ artifact_id: '1f9e0002-0000-4000-8000-000000000002', download_path: '//evil.host/x' }),
    ])
    const w = mountPanel()
    await w.find('[data-testid="artifact-panel-toggle"]').trigger('click')
    expect(w.findAll('[data-testid="artifact-download"]')).toHaveLength(0)
    const statics = w.findAll('[data-testid="artifact-name-static"]')
    expect(statics).toHaveLength(2)
    expect(statics[0]!.text()).toContain('report_20261101_1614.md')
  })
})

describe('ArtifactPanel：只读约束锁（PRD REQ-024「不可上传/改名/删除」——零控件断言）', () => {
  it('组件内零 input[type=file] / 零上传·删除·重命名语义钮（zh/en 双语扫面）', async () => {
    seedStore([item({}), codeOutputRow])
    const w = mountPanel()
    expect(w.findAll('input[type="file"]')).toHaveLength(0)
    expect(w.findAll('button')).toHaveLength(1) // 唯一按钮 = 折叠头钮
    expect(w.find('button').attributes('data-testid')).toBe('artifact-panel-toggle')
    // zh / en 文案面均不含破坏性动作词（防御未来误加控件——契约锁）
    for (const locale of ['zh-CN', 'en-US'] as const) {
      i18n.global.locale.value = locale
      const w2 = mountPanel()
      const text = w2.text()
      for (const forbidden of ['上传', '删除', '重命名', 'Upload', 'Delete', 'Rename']) {
        expect(text).not.toContain(forbidden)
      }
      w2.unmount()
    }
  })

  it('全部可点击 a 元素 href 均为 §5.3 下载线形（无外链/伪协议逃逸面）', async () => {
    seedStore([item({}), codeOutputRow])
    const w = mountPanel()
    await w.find('[data-testid="artifact-panel-toggle"]').trigger('click')
    const anchors = w.findAll('a')
    expect(anchors.length).toBeGreaterThan(0)
    const pattern = /^\/api\/v1\/threads\/[0-9a-f-]{36}\/artifacts\/[0-9a-f-]{36}\/download$/
    for (const a of anchors) expect(pattern.test(a.attributes('href') ?? '')).toBe(true)
  })
})

describe('ArtifactPanel：file_gen 过滤（M7 frontend-api.md §5 ArtifactPanel 行 v1.56 / OQ-64 并存——面板只渲染 report|code_output）', () => {
  const fileGenRow = item({
    artifact_id: '1f9e0003-0000-4000-8000-000000000003',
    artifact_type: 'file_gen',
    filename: '环境配置指南.pdf',
    content_type: 'application/pdf',
    size_bytes: 1200,
    created_at: '2026-12-24T00:00:00Z',
  })

  it('混合列表：file_gen 行不渲染，行数与头钮计数均为过滤后口径（生成文件归轮级 GeneratedFileZone）', async () => {
    seedStore([item({}), codeOutputRow, fileGenRow])
    const w = mountPanel()
    const toggle = w.find('[data-testid="artifact-panel-toggle"]')
    expect(toggle.exists()).toBe(true)
    expect(toggle.text()).toContain('2') // 计数=过滤后口径（不含 file_gen）
    await toggle.trigger('click')
    const rows = w.findAll('[data-testid="artifact-row"]')
    expect(rows).toHaveLength(2)
    for (const row of rows) expect(row.text()).not.toContain('环境配置指南.pdf')
  })

  it('纯 file_gen 列表：过滤后为空 → 整块不渲染（非空壳口径沿 A11——零「产物 0」占位）', () => {
    seedStore([fileGenRow])
    const w = mountPanel()
    expect(w.find('[data-testid="artifact-panel"]').exists()).toBe(false)
    expect(w.text()).toBe('')
  })
})
