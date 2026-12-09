/**
 * test/component/memory-applied-badge.test.ts — MemoryAppliedBadge 命中胶囊（REQ-040 记忆命中
 * 透明化，M6 批次 6；frontend-api.md §5 MemoryAppliedBadge 批次 6 消费激活注 v1.53 + §3 派发表
 * memory 行 + memory-api.md §5.2 冻结形状；设计稿 07-memory C 区 C-1 照稿）。
 *
 * 断言面：胶囊文本（已应用 {n} 条个人记忆）/ 默认折叠 + 点击展开/收起（aria-expanded）/
 * 展开条目（category 徽标 + channel 徽标 + text_head + 相关度 score——D10 数值呈现）/ profile_used
 * 附加行（已结合个人画像）/ text_head DOMPurify 纵深（脚本注入剥除、文本插值转义）/
 * 无 profile_used 无附加行 / en 双语。
 * 挂载点与数据双源（SSE memory 事件 + 2.5 memory_hits 对账）归 TurnBlock 测试与 store 单测
 * （turn-store.test.ts:269 memory 形态用例既有）——本文件只测组件本体。
 */
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import MemoryAppliedBadge from '@/components/answer/MemoryAppliedBadge.vue'
import { i18n } from '@/i18n'
import type { MemoryHits } from '@/types/api'

function hits(partial: Partial<MemoryHits> = {}): MemoryHits {
  return {
    profile_used: false,
    items: [
      {
        memory_id: '0b1f3a2e-0000-4000-8000-000000000001',
        text_head: '回答使用中文，代码注释用英文',
        category: 'style',
        channel: 'prompt',
        score: 0.62,
      },
    ],
    ...partial,
  }
}

function mountBadge(h: MemoryHits) {
  return mount(MemoryAppliedBadge, { props: { hits: h }, global: { plugins: [i18n] } })
}

describe('MemoryAppliedBadge：胶囊形态（REQ-040）', () => {
  it('胶囊渲染「已应用 N 条个人记忆」（items.length 驱动）+ aria-controls 展开面板', () => {
    const w = mountBadge(hits())
    const badge = w.find('[data-testid="memory-applied-badge"]')
    expect(badge.exists()).toBe(true)
    expect(badge.text()).toContain('已应用 1 条个人记忆')
    expect(badge.attributes('aria-expanded')).toBe('false')
    // 折叠态面板不渲染——aria-controls 指向派生 id（首条 memory_id），展开用例验证 id 一致
    expect(badge.attributes('aria-controls')).toBe('memory-applied-panel-0b1f3a2e-0000-4000-8000-000000000001')
    w.unmount()
  })

  it('默认折叠：面板不渲染；点击展开 → aria-expanded=true + 条目可见；再点收起', async () => {
    const w = mountBadge(hits())
    expect(w.find('[data-testid="memory-applied-panel"]').exists()).toBe(false)
    await w.find('[data-testid="memory-applied-badge"]').trigger('click')
    expect(w.find('[data-testid="memory-applied-badge"]').attributes('aria-expanded')).toBe('true')
    const panel = w.find('[data-testid="memory-applied-panel"]')
    expect(panel.exists()).toBe(true)
    // 面板 id 与胶囊 aria-controls 一致（a11y 锚点闭合）
    expect(panel.attributes('id')).toBe(w.find('[data-testid="memory-applied-badge"]').attributes('aria-controls'))
    const row = panel.find('[data-testid="memory-applied-row-0b1f3a2e-0000-4000-8000-000000000001"]')
    expect(row.exists()).toBe(true)
    // 条目四要素：category 徽标 + channel 徽标 + text_head + 相关度（D10 数值呈现）
    expect(row.text()).toContain('风格')
    expect(row.text()).toContain('回答提示')
    expect(row.text()).toContain('回答使用中文，代码注释用英文')
    expect(row.text()).toContain('0.62')
    // 再点收起
    await w.find('[data-testid="memory-applied-badge"]').trigger('click')
    expect(w.find('[data-testid="memory-applied-badge"]').attributes('aria-expanded')).toBe('false')
    expect(w.find('[data-testid="memory-applied-panel"]').exists()).toBe(false)
    w.unmount()
  })

  it('多条目逐行渲染（channel=rewrite 查询改写徽标）', async () => {
    const w = mountBadge(
      hits({
        items: [
          {
            memory_id: '0b1f3a2e-0000-4000-8000-000000000001',
            text_head: '回答使用中文，代码注释用英文',
            category: 'style',
            channel: 'prompt',
            score: 0.62,
          },
          {
            memory_id: '0b1f3a2e-0000-4000-8000-000000000002',
            text_head: '技术问题优先查官方文档站点',
            category: 'source',
            channel: 'rewrite',
            score: 0.48,
          },
        ],
      }),
    )
    expect(w.find('[data-testid="memory-applied-badge"]').text()).toContain('已应用 2 条个人记忆')
    await w.find('[data-testid="memory-applied-badge"]').trigger('click')
    const rows = w.findAll('[data-testid^="memory-applied-row-"]')
    expect(rows).toHaveLength(2)
    expect(rows[1]!.text()).toContain('查询改写')
    expect(rows[1]!.text()).toContain('0.48')
    w.unmount()
  })

  it('profile_used=true → 「已结合个人画像」附加行；false → 无附加行', async () => {
    const w = mountBadge(hits({ profile_used: true }))
    await w.find('[data-testid="memory-applied-badge"]').trigger('click')
    const extra = w.find('[data-testid="memory-applied-profile"]')
    expect(extra.exists()).toBe(true)
    expect(extra.text()).toContain('已结合个人画像')
    w.unmount()

    const w2 = mountBadge(hits({ profile_used: false }))
    await w2.find('[data-testid="memory-applied-badge"]').trigger('click')
    expect(w2.find('[data-testid="memory-applied-profile"]').exists()).toBe(false)
    w2.unmount()
  })

  it('text_head DOMPurify 纵深（frontend-api §8 安全铁律——先消毒再文本插值）：脚本注入剥除、HTML 形态失真为消毒内接受取舍', async () => {
    const w = mountBadge(
      hits({
        items: [
          {
            memory_id: '0b1f3a2e-0000-4000-8000-000000000003',
            text_head: '<script>alert(1)</script>回答使用中文<img src=x onerror=alert(2)>',
            category: 'style',
            channel: 'prompt',
            score: 0.5,
          },
        ],
      }),
    )
    await w.find('[data-testid="memory-applied-badge"]').trigger('click')
    const panel = w.find('[data-testid="memory-applied-panel"]')
    // script/img 标签剥除（消毒后残余为纯文本插值，无活性节点）
    expect(panel.find('script').exists()).toBe(false)
    expect(panel.find('img').exists()).toBe(false)
    expect(panel.text()).toContain('回答使用中文')
    w.unmount()
  })

  it('en 界面：胶囊与画像附加行随语言切换（zh/en 双包同步）', async () => {
    i18n.global.locale.value = 'en-US'
    const w = mountBadge(hits({ profile_used: true }))
    expect(w.find('[data-testid="memory-applied-badge"]').text()).toContain('Applied 1 personal memories')
    await w.find('[data-testid="memory-applied-badge"]').trigger('click')
    expect(w.find('[data-testid="memory-applied-profile"]').text()).toContain('Profile applied')
    w.unmount()
    i18n.global.locale.value = 'zh-CN'
  })
})
