/**
 * test/component/generated-file-zone.test.ts — GeneratedFileZone 组件层（M7 REQ-077/A63；
 * frontend-api.md §5 GeneratedFileZone 行 + §3 stage 行 v1.56/v1.57；设计稿 07-file-gen.html
 * 七板 D1~D13 消费面）。
 *
 * 覆盖（单元④-④ ask 指定面）：
 *   - 四态渲染：生成中（role=status + aria-live=polite + 零下载钮）/ 成功单文件卡（整卡单交互
 *     目标）/ 成功多文件列表（≤3 逐行）/ 失败（danger 淡底 + 可读原因 + 安抚 + 无重试钮）；
 *   - done 零文件防御：整块零渲染（非空壳 A63①）；
 *   - 类型视觉两层：已知类型（pdf/docx/xlsx）专属文字徽标 + 未知类型兜底（.md/.png 样例——
 *     i-file 图标块 + 扩展名 mono 徽标 + 零硬编码类型全称，D13）；
 *   - 下载守卫与降级：href 按 DOWNLOAD_PATH_PATTERN 构造（AnswerActions.vue:91 同款线形），
 *     非法 artifact_id 形态降级纯文本零 toast（不做 blob/createObjectURL）；
 *   - a11y 属性：aria-label 携带文件名·类型·大小（兜底行不含类型全称——⑦ 板注③）。
 */
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import GeneratedFileZone from '@/components/answer/GeneratedFileZone.vue'
import { i18n } from '@/i18n'
import type { ArtifactBrief } from '@/types/api'

const THREAD_ID = '7d2f0a1e-1c3b-4e5a-9d8f-0a1b2c3d4e5f'

/** ArtifactBrief 冻结五键合法条目（api.d.ts:682；artifact_id 为 v4 版本位合法值） */
function brief(partial: Partial<ArtifactBrief>): ArtifactBrief {
  return {
    artifact_id: 'b0af0003-0000-4000-8000-000000000003',
    artifact_type: 'file_gen',
    filename: '方案对比表_20261223-1430.xlsx',
    content_type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    size_bytes: 24576,
    ...partial,
  }
}

function mountZone(props: {
  state: 'idle' | 'running' | 'done' | 'failed'
  files?: ArtifactBrief[]
  failReason?: string | null
}) {
  return mount(GeneratedFileZone, {
    props: {
      state: props.state,
      files: props.files ?? [],
      threadId: THREAD_ID,
      failReason: props.failReason ?? null,
    },
    global: { plugins: [i18n] },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  i18n.global.locale.value = 'zh-CN'
})

describe('GeneratedFileZone：四态渲染（frontend-api.md §3 stage 行 v1.56 四态映射）', () => {
  it('生成中态：role=status + aria-live=polite + 正在生成文件… + 零按钮零下载（附属面零阻断）', () => {
    const w = mountZone({ state: 'running' })
    const zone = w.find('[data-testid="fgen-zone"]')
    expect(zone.exists()).toBe(true)
    expect(zone.attributes('role')).toBe('status')
    expect(zone.attributes('aria-live')).toBe('polite')
    expect(w.find('[data-testid="fgen-running"]').exists()).toBe(true)
    expect(w.text()).toContain('正在生成文件…')
    expect(w.findAll('button')).toHaveLength(0)
    expect(w.find('[data-testid="fgen-card"]').exists()).toBe(false)
    expect(w.find('[data-testid="fgen-fail"]').exists()).toBe(false)
  })

  it('成功单文件卡（已知 xlsx）：整卡 button 单交互目标 + 专属文字徽标 XLSX + aria-label 文件名·类型·大小齐备', async () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const file = brief({})
    const w = mountZone({ state: 'done', files: [file] })
    const card = w.find('[data-testid="fgen-card"]')
    expect(card.exists()).toBe(true)
    expect(card.element.tagName).toBe('BUTTON')
    // 专属文字徽标（D3：ftype 块字面 = 类型缩写大写；token 色面归样式类断言）
    expect(w.find('[data-testid="fgen-type"]').text()).toBe('XLSX')
    expect(w.find('[data-testid="fgen-name"]').text()).toBe(file.filename)
    // aria-label 携带完整文件名·类型全称·大小（D4/D10——读屏不截断）
    const label = card.attributes('aria-label') ?? ''
    expect(label).toContain('下载')
    expect(label).toContain(file.filename)
    expect(label).toContain('Excel 工作簿')
    expect(w.find('[data-testid="fgen-size"]').text()).not.toBe('')
    // 整卡点击 = 单一交互目标 → 构造 §5.3 下载线形锚点（等价 download_path 语义）
    await card.trigger('click')
    expect(clickSpy).toHaveBeenCalledTimes(1)
    // 评审 P1：contexts 元素经 instanceof 守卫收窄后再取 href（勿对 {} 直接取属性——TS2339）
    const anchor = clickSpy.mock.contexts[0]
    if (!(anchor instanceof HTMLAnchorElement)) throw new Error('下载未构造锚点元素')
    expect(anchor.href).toBe(`http://localhost:3000/api/v1/threads/${THREAD_ID}/artifacts/${file.artifact_id}/download`)
    clickSpy.mockRestore()
  })

  it('成功多文件列表：role=list + 共 N 个 aria-label + 逐行可下载（role=listitem）；>3 防御截断为 3（A61⑥ 上限面）', async () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const files = [
      brief({}),
      brief({ artifact_id: 'b0af0004-0000-4000-8000-000000000004', filename: '选型说明_20261223-1431.docx', content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' }),
      brief({ artifact_id: 'b0af0005-0000-4000-8000-000000000005', filename: '选型速览_20261223-1431.pdf', content_type: 'application/pdf' }),
      brief({ artifact_id: 'b0af0006-0000-4000-8000-000000000006', filename: '多余_20261223-1432.pdf', content_type: 'application/pdf' }),
    ]
    const w = mountZone({ state: 'done', files })
    const zone = w.find('[data-testid="fgen-zone"]')
    expect(zone.attributes('role')).toBe('list')
    expect(zone.attributes('aria-label')).toContain('3')
    const rows = w.findAll('[data-testid="fgen-row"]')
    expect(rows).toHaveLength(3) // ≤3 防御截断（服务端上限面，前端兜底）
    for (const row of rows) expect(row.attributes('role')).toBe('listitem')
    // 混合类型徽标字面（D3：PDF/DOCX/XLSX）
    expect(rows[0]!.find('[data-testid="fgen-type"]').text()).toBe('XLSX')
    expect(rows[1]!.find('[data-testid="fgen-type"]').text()).toBe('DOCX')
    expect(rows[2]!.find('[data-testid="fgen-type"]').text()).toBe('PDF')
    // 行级下载：点击第 1 行 → 该行 artifact_id 的下载线形
    await rows[0]!.trigger('click')
    const rowAnchor = clickSpy.mock.contexts[0]
    if (!(rowAnchor instanceof HTMLAnchorElement)) throw new Error('下载未构造锚点元素')
    expect(rowAnchor.href).toBe(
      `http://localhost:3000/api/v1/threads/${THREAD_ID}/artifacts/${files[0]!.artifact_id}/download`,
    )
    clickSpy.mockRestore()
  })

  it('失败态：danger 淡底 role=status + 可读原因透传 + 「正文不受影响」安抚 + 零按钮（无下载无重试 A63⑤）', () => {
    const w = mountZone({ state: 'failed', failReason: '文件生成失败：沙箱执行超时' })
    const fail = w.find('[data-testid="fgen-fail"]')
    expect(fail.exists()).toBe(true)
    expect(fail.attributes('role')).toBe('status')
    expect(w.find('[data-testid="fgen-fail-title"]').text()).toBe('文件生成失败：沙箱执行超时')
    expect(w.find('[data-testid="fgen-fail-desc"]').text()).toContain('正文不受影响')
    expect(w.findAll('button')).toHaveLength(0)
  })

  it('失败态原因缺省：回落 i18n 通用失败词条（detail 缺省防御——服务端话术权威透传为主路径）', () => {
    const w = mountZone({ state: 'failed', failReason: null })
    expect(w.find('[data-testid="fgen-fail-title"]').text()).toBe('文件生成失败')
    expect(w.find('[data-testid="fgen-fail-desc"]').text()).toContain('正文不受影响')
  })

  it('done 零文件：整块零渲染（非空壳 A63①——防御形态，正常 done 恒有 artifacts）', () => {
    const w = mountZone({ state: 'done', files: [] })
    expect(w.find('[data-testid="fgen-zone"]').exists()).toBe(false)
  })
})

describe('GeneratedFileZone：类型视觉两层映射（D3 专属 + D13 通用兜底）', () => {
  it('未知类型兜底卡（.md/.png 样例）：中性图标块 + 扩展名 mono 徽标 + 零硬编码类型全称（aria-label 不含类型名）', () => {
    const w = mountZone({
      state: 'done',
      files: [
        brief({ artifact_id: 'b0af0007-0000-4000-8000-000000000007', filename: '要点速记_20261223-1545.md', content_type: 'text/markdown', size_bytes: 3072 }),
        brief({ artifact_id: 'b0af0008-0000-4000-8000-000000000008', filename: '定位示意图_20261223-1545.png', content_type: 'image/png', size_bytes: 159744 }),
      ],
    })
    const rows = w.findAll('[data-testid="fgen-row"]')
    expect(rows).toHaveLength(2)
    for (const row of rows) {
      // 兜底图标块：i-file 图标（ftype 内无 PDF/DOCX/XLSX 专属字面）
      const badge = row.find('[data-testid="fgen-type"]')
      expect(badge.text()).not.toMatch(/^(PDF|DOCX|XLSX)$/)
      expect(badge.find('svg').exists()).toBe(true)
      // 扩展名 mono 徽标 = 文件名后缀（服务端净化身纯文本插值——禁 v-html 面）
      expect(row.find('[data-testid="fgen-ext"]').text()).toBe(`.${row.find('[data-testid="fgen-name"]').text().split('.').at(-1)}`)
      // aria-label 无类型全称（未知类型无全称可读——文件名+大小已足辨识，⑦ 板注③）
      const label = row.attributes('aria-label') ?? ''
      expect(label).not.toContain('Excel 工作簿')
      expect(label).not.toContain('Word 文档')
      expect(label).not.toContain('PDF 文档')
    }
    // 扩展名字面逐行核对
    expect(rows[0]!.find('[data-testid="fgen-ext"]').text()).toBe('.md')
    expect(rows[1]!.find('[data-testid="fgen-ext"]').text()).toBe('.png')
  })

  it('缺扩展名：按 content_type 子类型回退徽标（§5 v1.57 映射序——filename 扩展名缺省时按 content_type）', () => {
    const w = mountZone({
      state: 'done',
      files: [brief({ artifact_id: 'b0af0009-0000-4000-8000-000000000009', filename: '无后缀产物', content_type: 'application/pdf' })],
    })
    // application/pdf → 已知类型映射命中（badge 字面 PDF）
    expect(w.find('[data-testid="fgen-type"]').text()).toBe('PDF')
  })

  it('单文件未知类型兜底卡（.md 单卡形态）：中性图标块 + ext-pill 副行 + aria-label 不含类型全称（单卡=③板行形态的对偶覆盖面）', () => {
    const w = mountZone({
      state: 'done',
      files: [brief({ artifact_id: 'b0af0010-0000-4000-8000-000000000010', filename: '要点速记_20261223-1600.md', content_type: 'text/markdown', size_bytes: 3072 })],
    })
    const card = w.find('[data-testid="fgen-card"]')
    expect(card.exists()).toBe(true)
    // 兜底图标块（literal===null → i-file 图标、无 PDF/DOCX/XLSX 字面）
    const badge = w.find('[data-testid="fgen-type"]')
    expect(badge.text()).not.toMatch(/^(PDF|DOCX|XLSX)$/)
    expect(badge.find('svg').exists()).toBe(true)
    // 副行 ext-pill（单卡形态 .fgen-sub 内）——扩展名 mono 徽标字面
    expect(w.find('[data-testid="fgen-ext"]').text()).toBe('.md')
    // aria-label 无类型全称（⑦ 板注③：未知类型无全称可读）
    const label = card.attributes('aria-label') ?? ''
    expect(label).toContain('要点速记_20261223-1600.md')
    expect(label).not.toContain('Excel 工作簿')
    expect(label).not.toContain('Word 文档')
    expect(label).not.toContain('PDF 文档')
  })

  it('多文件混排含非法 artifact_id 行：该行降级纯文本（list-static 分支）、其余行照常可下载（D5 混排降级互不牵连）', async () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const files = [
      brief({}),
      brief({ artifact_id: 'corrupt-id', filename: '坏行速记.md', content_type: 'text/markdown', size_bytes: 2048 }),
      brief({ artifact_id: 'b0af0011-0000-4000-8000-000000000011', filename: '选型速览_20261223-1601.pdf', content_type: 'application/pdf' }),
    ]
    const w = mountZone({ state: 'done', files })
    // 列表形态保持（3 行投影）+ 恰一行降级静态（非交互 div）
    expect(w.findAll('[data-testid="fgen-row"]')).toHaveLength(2)
    const statics = w.findAll('[data-testid="fgen-static"]')
    expect(statics).toHaveLength(1)
    expect(statics[0]!.text()).toContain('坏行速记.md')
    await statics[0]!.trigger('click')
    expect(clickSpy).not.toHaveBeenCalled() // 降级行零交互
    // 合法行不受牵连：点击第 1 行照常触发下载
    await w.findAll('[data-testid="fgen-row"]')[0]!.trigger('click')
    expect(clickSpy).toHaveBeenCalledTimes(1)
    clickSpy.mockRestore()
  })
})

describe('GeneratedFileZone：下载守卫与降级（AnswerActions.vue:91 DOWNLOAD_PATH_PATTERN 同款线形）', () => {
  it('非法 artifact_id 形态：降级纯文本零交互（无 button 语义零 anchor click、零 toast）', async () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const w = mountZone({ state: 'done', files: [brief({ artifact_id: 'not-a-uuid' })] })
    // 降级：卡体不再是交互目标（div 承载），文件名仍可读
    expect(w.find('[data-testid="fgen-card"]').exists()).toBe(false)
    expect(w.find('[data-testid="fgen-row"]').exists()).toBe(false)
    expect(w.find('[data-testid="fgen-static"]').exists()).toBe(true)
    expect(w.find('[data-testid="fgen-name"]').text()).toContain('方案对比表')
    await w.find('[data-testid="fgen-static"]').trigger('click')
    expect(clickSpy).not.toHaveBeenCalled()
    clickSpy.mockRestore()
  })

  it('降级卡 × 未知类型正交形态：非法 id 单卡兜底行（generic 图标 + ext-pill 副行齐备——两层视觉与守卫互不吞没）', () => {
    const w = mountZone({
      state: 'done',
      files: [brief({ artifact_id: 'corrupt-generic', filename: '坏行速记.md', content_type: 'text/markdown', size_bytes: 2048 })],
    })
    const staticCard = w.find('[data-testid="fgen-static"]')
    expect(staticCard.exists()).toBe(true)
    // 兜底视觉在降级卡内不缺位（i-file 图标 + ext-pill 副行）
    const badge = w.find('[data-testid="fgen-type"]')
    expect(badge.text()).not.toMatch(/^(PDF|DOCX|XLSX)$/)
    expect(badge.find('svg').exists()).toBe(true)
    expect(w.find('[data-testid="fgen-ext"]').text()).toBe('.md')
    expect(w.find('[data-testid="fgen-name"]').text()).toContain('坏行速记.md')
  })
})

describe('GeneratedFileZone：rows>3 防御截断可见注记（评审 P2 #5——OQ-56 契约 ≤3、后端收域后防御面如实）', () => {
  it('files>3：渲染「仅显示前 3 个（上限见设置）」可见注记（zh 缺省 locale）', () => {
    const files = [
      brief({}),
      brief({ artifact_id: 'b0af0004-0000-4000-8000-000000000004', filename: '选型说明_20261223-1431.docx', content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' }),
      brief({ artifact_id: 'b0af0005-0000-4000-8000-000000000005', filename: '选型速览_20261223-1431.pdf', content_type: 'application/pdf' }),
      brief({ artifact_id: 'b0af0006-0000-4000-8000-000000000006', filename: '多余_20261223-1432.pdf', content_type: 'application/pdf' }),
    ]
    const w = mountZone({ state: 'done', files })
    const note = w.find('[data-testid="fgen-truncated-note"]')
    expect(note.exists()).toBe(true)
    expect(note.text()).toBe('仅显示前 3 个（上限见设置）')
    // 行仍为 ≤3 截断面（注记是如实披露，不放大渲染面）
    expect(w.findAll('[data-testid="fgen-row"]')).toHaveLength(3)
  })

  it('files>3 + en locale：注记走英文词条（i18n zh/en 同步——§7 键域纪律）', () => {
    i18n.global.locale.value = 'en-US'
    const files = [
      brief({}),
      brief({ artifact_id: 'b0af0004-0000-4000-8000-000000000004', filename: 'a_20261223-1431.docx', content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' }),
      brief({ artifact_id: 'b0af0005-0000-4000-8000-000000000005', filename: 'b_20261223-1431.pdf', content_type: 'application/pdf' }),
      brief({ artifact_id: 'b0af0006-0000-4000-8000-000000000006', filename: 'c_20261223-1432.pdf', content_type: 'application/pdf' }),
    ]
    const w = mountZone({ state: 'done', files })
    const note = w.find('[data-testid="fgen-truncated-note"]')
    expect(note.exists()).toBe(true)
    expect(note.text()).not.toBe('')
    expect(note.text()).not.toContain('仅显示前 3 个')
  })

  it('files≤3（恰 3 个列表形态）：零注记（防御面仅在超限时出现，正常面零噪音）', () => {
    const files = [
      brief({}),
      brief({ artifact_id: 'b0af0004-0000-4000-8000-000000000004', filename: '选型说明_20261223-1431.docx', content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' }),
      brief({ artifact_id: 'b0af0005-0000-4000-8000-000000000005', filename: '选型速览_20261223-1431.pdf', content_type: 'application/pdf' }),
    ]
    const w = mountZone({ state: 'done', files })
    expect(w.find('[data-testid="fgen-truncated-note"]').exists()).toBe(false)
  })

  it('单文件卡形态：零注记（1≤3 恒不触发）', () => {
    const w = mountZone({ state: 'done', files: [brief({})] })
    expect(w.find('[data-testid="fgen-truncated-note"]').exists()).toBe(false)
  })
})
