/**
 * test/component/stage-thinking-disclosure.test.ts — StageThinkingDisclosure 组件层
 * （v1.49 增，B23/REQ-070；frontend-api.md §5 Timeline 行折叠思考链交互形态）。
 *
 * 判定面：空内容零渲染 / 默认折叠 + a11y（aria-expanded/controls）/ 展开流逝播放（打字机）
 * / 回看态同样播放 / 播放中收起数据不丢、重开续播 / 聚合帧替换重播 / [n] 不解析。
 */
import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import StageThinkingDisclosure from '@/components/answer/StageThinkingDisclosure.vue'
import { i18n } from '@/i18n'

function mountDisclosure(content: string, streaming = false) {
  return mount(StageThinkingDisclosure, {
    props: { content, streaming },
    global: { plugins: [i18n] },
  })
}

describe('StageThinkingDisclosure（组件层）', () => {
  it('空内容不渲染（无空区块原则——thinking 档位关/low 档思考流可能极短或为空）', () => {
    const w = mountDisclosure('')
    expect(w.find('[data-testid="stage-thinking"]').exists()).toBe(false)
  })

  it('默认折叠：入口在、body 隐藏、aria-expanded=false、aria-controls 指向 body id（Tab 可达 button）', () => {
    const w = mountDisclosure('先比较事件模型…', true)
    const toggle = w.find('[data-testid="stage-thinking-toggle"]')
    expect(toggle.exists()).toBe(true)
    expect(toggle.attributes('aria-expanded')).toBe('false')
    const bodyId = toggle.attributes('aria-controls')
    expect(bodyId).toBeTruthy()
    expect(w.find(`#${bodyId}`).exists()).toBe(true)
    expect(w.find('[data-testid="stage-thinking-body"]').attributes('style')).toContain('display: none')
    // a11y 词条（frontend-api.md §7 v1.49：展开/收起思考过程）
    expect(toggle.attributes('title')).toBe('展开思考过程')
  })

  it('点击展开：按流逝（打字机）方式逐步显示、最终全文可见；aria-expanded=true', async () => {
    vi.useFakeTimers()
    const w = mountDisclosure('一二三四五六七八九十')
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    expect(w.find('[data-testid="stage-thinking-toggle"]').attributes('aria-expanded')).toBe('true')
    expect(w.find('[data-testid="stage-thinking-body"]').text()).not.toBe('一二三四五六七八九十') // 非一次性整段
    await vi.advanceTimersByTimeAsync(500) // floor=2/帧 + 追赶：~1s 内播完
    expect(w.find('[data-testid="stage-thinking-body"]').text()).toBe('一二三四五六七八九十')
    expect(w.find('[data-testid="stage-thinking-toggle"]').attributes('title')).toBe('收起思考过程')
    vi.useRealTimers()
  })

  it('回看态（streaming=false）同样播放流逝（非一次性整段）', async () => {
    vi.useFakeTimers()
    const w = mountDisclosure('回看全文内容九个字', false)
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    expect(w.find('[data-testid="stage-thinking-body"]').text()).not.toBe('回看全文内容九个字')
    await vi.advanceTimersByTimeAsync(500)
    expect(w.find('[data-testid="stage-thinking-body"]').text()).toBe('回看全文内容九个字')
    vi.useRealTimers()
  })

  it('播放中再点收起：数据不丢（进度保留），重开续播至全文', async () => {
    vi.useFakeTimers()
    const w = mountDisclosure('甲乙丙丁戊己庚辛壬癸')
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    await vi.advanceTimersByTimeAsync(32) // 播放中段
    const partial = w.find('[data-testid="stage-thinking-body"]').text()
    expect(partial.length).toBeGreaterThan(0)
    expect(partial.length).toBeLessThan(10)
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click') // 收起
    expect(w.find('[data-testid="stage-thinking-body"]').attributes('style')).toContain('display: none')
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click') // 重开
    await vi.advanceTimersByTimeAsync(500)
    expect(w.find('[data-testid="stage-thinking-body"]').text()).toBe('甲乙丙丁戊己庚辛壬癸')
    vi.useRealTimers()
  })

  it('running 期展开实时跟随 delta：前缀追加续播（进度保留不归零）', async () => {
    vi.useFakeTimers()
    const w = mountDisclosure('增量甲', true)
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    await vi.advanceTimersByTimeAsync(200)
    expect(w.find('[data-testid="stage-thinking-body"]').text()).toBe('增量甲')
    await w.setProps({ content: '增量甲增量乙' }) // delta 追加
    await vi.advanceTimersByTimeAsync(300)
    expect(w.find('[data-testid="stage-thinking-body"]').text()).toBe('增量甲增量乙')
    vi.useRealTimers()
  })

  it('聚合帧整体替换（非前缀）：进度归零重播，终值=权威全文（v1.52 形态二）', async () => {
    vi.useFakeTimers()
    const w = mountDisclosure('增量甲增量乙', true)
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    await vi.advanceTimersByTimeAsync(200)
    await w.setProps({ content: '聚合帧权威全文' }) // 非既有前缀 → 替换
    await vi.advanceTimersByTimeAsync(500)
    expect(w.find('[data-testid="stage-thinking-body"]').text()).toBe('聚合帧权威全文')
    vi.useRealTimers()
  })

  it('渲染通道不解析 [n]（§3：思考链可能回显外部片段，不经引用解析、净化底线不变）', async () => {
    vi.useFakeTimers()
    const w = mountDisclosure('引用 [1] 待对齐', false)
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    await vi.advanceTimersByTimeAsync(500)
    expect(w.find('sup.cite').exists()).toBe(false)
    expect(w.text()).toContain('[1]')
    vi.useRealTimers()
  })

  it('F3 消毒回归锁：回显网页片段不产 img、无 href 可点外链、链接文案保留为纯文本（安全审计要求）', async () => {
    vi.useFakeTimers()
    const payload = '读到 ![](https://evil.example/track.png) 一张图，详见 [点此](https://evil.example)'
    const w = mountDisclosure(payload, false)
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    await vi.advanceTimersByTimeAsync(600)
    const body = w.find('[data-testid="stage-thinking-body"]')
    expect(body.find('img').exists()).toBe(false) // 外链图片 = IP 追踪面 → 白名单摘除
    expect(body.find('a').exists()).toBe(false) // 钓鱼外链面 → a 剥壳（DOMPurify unwrap 保文本）
    expect(body.html()).not.toContain('href')
    expect(body.html()).not.toContain('https://evil.example')
    expect(body.text()).toContain('点此') // 链接文案保留（内容不丢）
    vi.useRealTimers()
  })

  it('F3 消毒回归锁：javascript: 与 onerror 载荷中和（无 a 无 img，原始 HTML 落转义文本）', async () => {
    vi.useFakeTimers()
    const payload = '[x](javascript:alert(1)) 与 <img src=x onerror=alert(1)>'
    const w = mountDisclosure(payload, false)
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    await vi.advanceTimersByTimeAsync(600)
    const body = w.find('[data-testid="stage-thinking-body"]')
    expect(body.find('a').exists()).toBe(false)
    expect(body.find('img').exists()).toBe(false)
    expect(body.html()).not.toContain('href=')
    expect(body.html()).not.toContain('<img') // 原始 HTML 落转义文本（&lt;img … onerror=… 为字面文本，非元素）
    expect(body.text()).toContain('onerror=alert(1)') // 载荷以纯文本可见（转义保形）、无执行面
    vi.useRealTimers()
  })

  it('F4 展开态滚动跟随：贴底（距底 ≤80px）自动滚底；用户上滚阅读（>80px）不被拉回', async () => {
    vi.useFakeTimers()
    const w = mountDisclosure('甲'.repeat(400), true)
    const body = w.find('[data-testid="stage-thinking-body"]').element as HTMLElement
    // jsdom 无布局：以实例属性替身模拟滚动几何（scrollTop 可写、scrollHeight/clientHeight 固定）
    let scrollTop = 0
    Object.defineProperty(body, 'scrollTop', {
      get: () => scrollTop,
      set: (v: number) => {
        scrollTop = v
      },
      configurable: true,
    })
    Object.defineProperty(body, 'scrollHeight', { get: () => 2000, configurable: true })
    Object.defineProperty(body, 'clientHeight', { get: () => 500, configurable: true })
    // 展开即播放：贴底态（初始 nearBottom=true）→ 渲染推进持续自动滚底
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    await vi.advanceTimersByTimeAsync(120)
    expect(scrollTop).toBe(2000) // 自动跟随到容器底
    // 用户上滚（距底 2000-300-500=1200 > 80px）：后续渲染不再拉回
    scrollTop = 300
    await w.find('[data-testid="stage-thinking-body"]').trigger('scroll')
    await w.setProps({ content: '甲'.repeat(400) + '后续增量内容' })
    await vi.advanceTimersByTimeAsync(300)
    expect(scrollTop).toBe(300) // 视口不动（上滚阅读不被打断）
    // 滚回贴底（距底 2000-1500-500=0 ≤ 80px）+ 新内容到达：恢复自动滚底
    scrollTop = 1500
    await w.find('[data-testid="stage-thinking-body"]').trigger('scroll')
    await w.setProps({ content: '甲'.repeat(400) + '后续增量内容' + '恢复跟随增量' })
    await vi.advanceTimersByTimeAsync(150)
    expect(scrollTop).toBe(2000) // 重新自动滚底
    vi.useRealTimers()
  })

  it('流式期头部打字光标：streaming 或播放中显示；播完且非流式不显示', async () => {
    vi.useFakeTimers()
    const w = mountDisclosure('短内容', false)
    await w.find('[data-testid="stage-thinking-toggle"]').trigger('click')
    expect(w.find('.caret').exists()).toBe(true) // 播放中
    await vi.advanceTimersByTimeAsync(500)
    expect(w.find('.caret').exists()).toBe(false) // 播完且非流式
    vi.useRealTimers()
  })
})
