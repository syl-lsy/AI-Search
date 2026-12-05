/**
 * test/component/timeline.test.ts — Timeline 步骤时间线组件层（覆盖率恢复批补测 + B23 判定面）。
 *
 * 纯投影组件：SSE stage 状态机（done/running/failed/pending 图标与副行）+ 排队占位 +
 * compact 瞬态提示 + 展开/折叠状态机（生成中默认展开、终态默认折叠、用户切换让位）+
 * B23（v1.49）：阶段行常驻序号+名称（label 两来源 + done 后文字不消失）+ 阶段折叠思考链挂载。
 */
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import Timeline from '@/components/answer/Timeline.vue'
import { i18n } from '@/i18n'
import type { TimelineStage } from '@/stores/turn'
import type { AskMode, TurnStatus } from '@/types/api'

function stage(partial: Partial<TimelineStage> & Pick<TimelineStage, 'stage_key' | 'status'> & { segId?: string }): TimelineStage {
  // segId 缺省派生（测试助手便利性；生产构造点 store 侧恒显式赋值）
  const { segId, ...rest } = partial
  return { segId: segId ?? `${partial.stage_key}#0`, ...rest }
}

function mountTimeline(
  stages: TimelineStage[],
  status: TurnStatus,
  showCompactNote = false,
  opts: { thinking?: Record<string, string>; mode?: AskMode } = {},
) {
  return mount(Timeline, {
    props: { stages, status, showCompactNote, thinking: opts.thinking, mode: opts.mode ?? 'fast' },
    global: { plugins: [i18n] },
  })
}

const MIXED: TimelineStage[] = [
  stage({ stage_key: 'rewrite', status: 'done', label: '改写查询' }),
  stage({ stage_key: 'search', status: 'running', progress: { current: 2, total: 5 } }),
  stage({ stage_key: 'read', status: 'failed' }),
]

describe('Timeline 步骤时间线', () => {
  it('无步骤且非排队 → 整块不渲染（hasSteps false 分支）', () => {
    const w = mountTimeline([], 'completed')
    expect(w.find('[data-testid="timeline"]').exists()).toBe(false)
  })

  it('排队轮：占位节点 + 头部排队说明 + 默认展开', () => {
    const w = mountTimeline([], 'queued')
    expect(w.find('[data-testid="timeline"]').exists()).toBe(true)
    expect(w.find('[data-testid="queued-placeholder"]').exists()).toBe(true)
    expect(w.find('.tl-head').text()).toContain('排队中')
    expect(w.find('.tl-head').attributes('aria-expanded')).toBe('true')
  })

  it('生成中默认展开：混合状态图标（done ✓ / running ●+caret+进度 / failed !）', () => {
    const w = mountTimeline(MIXED, 'running')
    const steps = w.findAll('.tl-step')
    expect(steps).toHaveLength(3)
    // done：勾图标；running：● + caret + 进度 2/5；failed：! 与 danger 语义类
    expect(steps[0]!.find('.tl-ico svg').exists()).toBe(true)
    expect(steps[1]!.find('.tl-label .caret').exists()).toBe(true)
    expect(steps[1]!.find('.tl-sub').text()).toBe('2/5')
    expect(steps[2]!.text()).toContain('!')
    expect(steps[2]!.find('.tl-ico').classes()).toContain('failed')
    expect(w.find('.tl-head').attributes('aria-expanded')).toBe('true')
  })

  it('B23 常驻序号+名称：每行「N 名称」、done/failed 后文字不消失（bug 修复核心）', () => {
    const w = mountTimeline(MIXED, 'completed')
    const labels = w.findAll('.tl-label')
    expect(labels).toHaveLength(3)
    // 序号=时间线出现序（1 起）；label 非空显示 label
    expect(labels[0]!.text()).toContain('1')
    expect(labels[0]!.text()).toContain('改写查询')
    // label 缺省回落 stage_key→i18n 静态名（非裸 key）
    expect(labels[1]!.text()).toContain('2')
    expect(labels[1]!.text()).toContain('检索')
    expect(labels[1]!.text()).not.toContain('search')
    // failed 后名称仍在（done/failed 后文字不消失）
    expect(labels[2]!.text()).toContain('3')
    expect(labels[2]!.text()).toContain('阅读网页')
  })

  it('B23 write 完成态名按 mode：fast=撰写回答 / deep=撰写报告；running=综合中', () => {
    const stages: TimelineStage[] = [stage({ stage_key: 'write', status: 'done' })]
    expect(mountTimeline(stages, 'completed', false, { mode: 'fast' }).find('.tl-label').text()).toContain('撰写回答')
    expect(mountTimeline(stages, 'completed', false, { mode: 'deep' }).find('.tl-label').text()).toContain('撰写报告')
    const running: TimelineStage[] = [stage({ stage_key: 'write', status: 'running' })]
    expect(mountTimeline(running, 'running', false, { mode: 'deep' }).find('.tl-label').text()).toContain('综合中')
  })

  it('B23 阶段折叠思考链：该段非空才渲染入口（按 segId 锚定）、空段不渲染；同 stage_key 多段各锚各段', () => {
    const stages: TimelineStage[] = [
      stage({ stage_key: 'plan', status: 'done', segId: 'plan#0' }),
      stage({ stage_key: 'write', status: 'running', segId: 'write#0' }),
    ]
    const thinking = { 'plan#0': '规划思考全文', 'write#0': '' }
    const w = mountTimeline(stages, 'running', false, { thinking })
    const disclosures = w.findAll('[data-testid="stage-thinking"]')
    expect(disclosures).toHaveLength(1) // write#0 空段零渲染（无空区块原则）
    expect(disclosures[0]!.text()).toContain('思考过程')
    // 多段各锚各段：regenerate 追加段（write#1）内容挂在其自身行下
    const stages2: TimelineStage[] = [
      stage({ stage_key: 'write', status: 'done', segId: 'write#0' }),
      stage({ stage_key: 'write', status: 'done', segId: 'write#1' }),
    ]
    const w2 = mountTimeline(stages2, 'completed', false, { thinking: { 'write#0': '旧段', 'write#1': '新段' } })
    const two = w2.findAll('[data-testid="stage-thinking"]')
    expect(two).toHaveLength(2)
    expect(two[0]!.find('[data-testid="stage-thinking-toggle"]').attributes('aria-controls')).not.toBe(
      two[1]!.find('[data-testid="stage-thinking-toggle"]').attributes('aria-controls'),
    )
  })

  it('F1 组件级锁（fast regenerate）：追加行两行渲染、行序号顺延不重排、旧段折叠区仍可达可展开', async () => {
    // store 侧 F1 追加行后的 SSE 实时投影形态：write#0（done，旧段）+ write#1（running，新段）
    const stages: TimelineStage[] = [
      stage({ stage_key: 'rewrite', status: 'done' }),
      stage({ stage_key: 'write', status: 'done', segId: 'write#0' }),
      stage({ stage_key: 'write', status: 'running', segId: 'write#1', label: '综合中' }),
    ]
    const w = mountTimeline(stages, 'running', false, { thinking: { 'write#0': '旧段思考全文' }, mode: 'fast' })
    const steps = w.findAll('.tl-step')
    expect(steps).toHaveLength(3) // 原时间线保留 + 追加行（frontend-api §3「原时间线+追加段」）
    // 行序号顺延不重排：1 rewrite / 2 write#0 / 3 write#1
    expect(steps[0]!.find('.tl-no').text()).toBe('1')
    expect(steps[1]!.find('.tl-no').text()).toBe('2')
    expect(steps[2]!.find('.tl-no').text()).toBe('3')
    // 旧段行状态与名称不变（done 行不被新段覆写）
    expect(steps[1]!.classes()).toContain('done')
    expect(steps[2]!.classes()).toContain('running')
    // 旧段折叠区仍可达：入口挂在 write#0 行下，展开可见旧段思考全文
    const oldDisclosure = steps[1]!.find('[data-testid="stage-thinking"]')
    expect(oldDisclosure.exists()).toBe(true)
    expect(oldDisclosure!.find('[data-testid="stage-thinking-toggle"]').attributes('aria-expanded')).toBe('false')
    await oldDisclosure!.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    expect(oldDisclosure!.find('[data-testid="stage-thinking-toggle"]').attributes('aria-expanded')).toBe('true')
  })

  it('F1 组件级锁（deep regenerate）：deep 重放起点=write 追加段，plan/search 旧行与新 write 行共存', () => {
    const stages: TimelineStage[] = [
      stage({ stage_key: 'plan', status: 'done', segId: 'plan#0' }),
      stage({ stage_key: 'search', status: 'done', segId: 'search#0' }),
      stage({ stage_key: 'write', status: 'done', segId: 'write#0' }),
      stage({ stage_key: 'write', status: 'running', segId: 'write#1', label: '综合中' }),
    ]
    const w = mountTimeline(stages, 'running', false, {
      thinking: { 'plan#0': '规划思考', 'write#0': '旧报告段思考' },
      mode: 'deep',
    })
    const steps = w.findAll('.tl-step')
    expect(steps).toHaveLength(4)
    // 旧 write#0 行折叠区可达（旧段思考链承载行未被夺走）；新 write#1 行 running
    const oldWriteDisclosure = steps[2]!.find('[data-testid="stage-thinking"]')
    expect(oldWriteDisclosure.exists()).toBe(true)
    expect(steps[3]!.classes()).toContain('running')
    expect(steps[3]!.find('.tl-label').text()).toContain('综合中')
    // 新段行思考链空缓冲 → 无空区块（入口不渲染）
    expect(steps[3]!.find('[data-testid="stage-thinking"]').exists()).toBe(false)
  })

  it('进度 total 缺省回落省略号；detail 副行渲染；deep 子代理 pills 双态（done ok / running run）', () => {
    const stages: TimelineStage[] = [
      stage({
        stage_key: 'plan',
        status: 'done',
        label: '检索',
        progress: { current: 3 },
        detail: '两路并行',
        extra: {
          strategy: 'web',
          subagents: [
            { subtopic: 'A 主题', status: 'done' },
            { subtopic: 'B 主题', status: 'running' },
          ],
        },
      }),
    ]
    const w = mountTimeline(stages, 'running')
    expect(w.find('.tl-sub').text()).toBe('3/…')
    expect(w.findAll('.tl-sub')[2]!.text()).toBe('两路并行')
    expect(w.findAll('.tl-sub')[1]!.text()).toContain('A 主题')
    const pills = w.findAll('.ap')
    expect(pills).toHaveLength(2)
    expect(pills[0]!.classes()).toContain('ok')
    expect(pills[1]!.classes()).toContain('run')
  })

  it('终态默认折叠（aria-expanded=false，body v-show 隐藏）；手动点击切换', async () => {
    const w = mountTimeline(MIXED, 'completed')
    expect(w.find('.tl-head').attributes('aria-expanded')).toBe('false')
    await w.find('.tl-head').trigger('click')
    expect(w.find('.tl-head').attributes('aria-expanded')).toBe('true')
    await w.find('.tl-head').trigger('click')
    expect(w.find('.tl-head').attributes('aria-expanded')).toBe('false')
  })

  it('状态迁移状态机：running→completed 自动折叠；completed→queued 自动展开（用户手动态让位）', async () => {
    const w = mountTimeline(MIXED, 'running')
    await w.setProps({ status: 'completed' })
    expect(w.find('.tl-head').attributes('aria-expanded')).toBe('false')
    await w.setProps({ status: 'queued' })
    expect(w.find('.tl-head').attributes('aria-expanded')).toBe('true')
  })

  it('compact 瞬态提示：showCompactNote 驱动渲染', () => {
    const w = mountTimeline(MIXED, 'running', true)
    expect(w.find('[data-testid="compact-note"]').exists()).toBe(true)
    expect(w.find('[data-testid="compact-note"]').text()).toContain('正在整理研究上下文')
  })
})
