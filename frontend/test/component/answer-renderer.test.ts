/**
 * test/component/answer-renderer.test.ts — AnswerRenderer 组件层（渲染 + 事件上抛）。
 * 纯渲染逻辑（净化/[n]/标题 id）归 unit/markdown-render.test.ts；本层断言装配行为：
 * v-html 注入、cite 点击/键盘上抛、标题 id 生成（renderer.ts 契约保留）。
 * 【2026-11-14 修复项③】headings 上抛事件已移除（锚点只保留用户问题）——标题 id 生成
 * 本身保留（锚点 scrollIntoView 定位目标），组件不再向父级上抛标题集。
 * 代码块操作钮（复制/下载，事件委托消费 renderer.ts 注入的 chrome）随本批 TDD 增补。
 */
import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Mock } from 'vitest'

import AnswerRenderer from '@/components/markdown/AnswerRenderer.vue'
import { i18n, setLocale } from '@/i18n'

describe('AnswerRenderer（组件层）', () => {
  it('渲染 markdown 内容（v-html 注入）', () => {
    const w = mount(AnswerRenderer, { props: { markdown: '# 大标题\n\n正文段落', headingPrefix: 't0' } })
    expect(w.find('[data-testid="answer-renderer"]').exists()).toBe(true)
    expect(w.find('h1').text()).toBe('大标题')
    expect(w.text()).toContain('正文段落')
  })

  it('标题 id 生成保留（锚点定位目标）；headings 事件不再上抛（修复项③）', () => {
    const w = mount(AnswerRenderer, {
      props: { markdown: '## 分层关系\n\n正文', headingPrefix: 't9' },
    })
    expect(w.find('h2').attributes('id')).toBe('t9-h-0')
    expect(w.emitted('headings')).toBeUndefined()
  })

  it('点击 sup.cite → cite(refNo) 上抛（[n] 与 sources 联动入口）', async () => {
    const w = mount(AnswerRenderer, {
      props: { markdown: '动态扇出 [3]。', headingPrefix: 't0' },
    })
    await w.find('sup.cite').trigger('click')
    expect(w.emitted('cite')).toEqual([[3]])
  })

  it('键盘 Enter 于 sup.cite → cite 上抛（tabindex+role=button 可达）', async () => {
    const w = mount(AnswerRenderer, {
      props: { markdown: '见 [2]。', headingPrefix: 't0' },
    })
    const sup = w.find('sup.cite')
    expect(sup.attributes('tabindex')).toBe('0')
    await sup.trigger('keydown', { key: 'Enter' })
    expect(w.emitted('cite')).toEqual([[2]])
    await sup.trigger('keydown', { key: ' ' })
    expect(w.emitted('cite')).toHaveLength(2)
  })

  it('markdown 增量更新（流式 token 追加）→ 内容跟随刷新且无 headings 上抛', async () => {
    const w = mount(AnswerRenderer, {
      props: { markdown: '第一段', headingPrefix: 't1' },
    })
    await w.setProps({ markdown: '第一段\n\n## 新章节' })
    expect(w.text()).toContain('第一段')
    expect(w.text()).toContain('新章节')
    expect(w.find('h2').attributes('id')).toBe('t1-h-0')
    expect(w.emitted('headings')).toBeUndefined()
  })
})

describe('代码块操作钮（事件委托——renderer.ts 注入 chrome 的消费面）', () => {
  const TS_BLOCK = '```ts\nconst answer: number = 42\n```'
  const CODE_TEXT = 'const answer: number = 42\n'

  /** 微任务排空（copy 链路两跳：click → copyTextWithFallback → 反馈态同步落） */
  async function drainMicrotasks(): Promise<void> {
    await Promise.resolve()
    await Promise.resolve()
  }

  function mountRenderer(markdown: string, headingPrefix = 't0', attachToBody = false) {
    return mount(AnswerRenderer, {
      props: { markdown, headingPrefix },
      global: { plugins: [i18n] },
      attachTo: attachToBody ? document.body : undefined,
    })
  }

  /** jsdom navigator 无 clipboard——按需注入并可还原 */
  function stubClipboard(value: unknown): { restore: () => void } {
    const original = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    Object.defineProperty(navigator, 'clipboard', { value, configurable: true })
    return {
      restore: () => {
        if (original) Object.defineProperty(navigator, 'clipboard', original)
        else delete (navigator as unknown as { clipboard?: unknown }).clipboard
      },
    }
  }

  /** jsdom 无 document.execCommand——按需注入 mock 并还原（vi.spyOn 会因属性缺失报错） */
  function stubExecCommand(impl: (...args: unknown[]) => boolean): { mock: Mock; restore: () => void } {
    const mock = vi.fn(impl)
    Object.defineProperty(document, 'execCommand', { value: mock, configurable: true, writable: true })
    return { mock, restore: () => delete (document as unknown as { execCommand?: unknown }).execCommand }
  }

  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    setLocale('zh-CN')
  })

  it('chrome 渲染：wrapper/语言标签/两按钮 + 词条 aria-label（zh-CN）+ 事件委托不破坏 sup.cite 联动', async () => {
    const w = mountRenderer(`${TS_BLOCK}\n\n正文 [3]。`)
    expect(w.find('.code-block').exists()).toBe(true)
    expect(w.find('.code-block-lang').text()).toBe('ts')
    const copyBtn = w.find('button[data-code-action="copy"]')
    const dlBtn = w.find('button[data-code-action="download"]')
    expect(copyBtn.exists()).toBe(true)
    expect(dlBtn.exists()).toBe(true)
    // 原生 button 语义（键盘可达的基础：Enter/Space 由浏览器原生激活）
    expect(copyBtn.element instanceof HTMLButtonElement).toBe(true)
    expect(copyBtn.attributes('type')).toBe('button')
    expect(copyBtn.attributes('aria-label')).toBe('复制代码')
    expect(copyBtn.attributes('title')).toBe('复制代码')
    expect(dlBtn.attributes('aria-label')).toBe('下载代码')
    // 既有 sup.cite 委托不受注入影响
    await w.find('sup.cite').trigger('click')
    expect(w.emitted('cite')).toEqual([[3]])
  })

  it('copy 成功：clipboard 写入代码原文（textContent）+ 反馈态（copied 类+已复制 aria）+ 定时自恢复', async () => {
    const writeText = vi.fn<(text: string) => Promise<void>>().mockResolvedValue(undefined)
    const stub = stubClipboard({ writeText })
    try {
      const w = mountRenderer(TS_BLOCK)
      const btn = w.find('button[data-code-action="copy"]')
      await btn.trigger('click')
      await drainMicrotasks()
      expect(writeText).toHaveBeenCalledTimes(1)
      expect(writeText.mock.calls[0]?.[0]).toBe(CODE_TEXT)
      expect(btn.classes()).toContain('copied')
      expect(btn.attributes('aria-label')).toBe('已复制')
      // 自恢复：反馈窗过后图标/文案还原
      vi.advanceTimersByTime(1600)
      expect(btn.classes()).not.toContain('copied')
      expect(btn.attributes('aria-label')).toBe('复制代码')
    } finally {
      stub.restore()
    }
  })

  it('copy 降级路径：clipboard API 不可用 → 隐藏 textarea + execCommand（成功仍有反馈态，textarea 已清理）', async () => {
    const stub = stubClipboard(undefined)
    const execStub = stubExecCommand(() => true)
    try {
      const w = mountRenderer(TS_BLOCK)
      const btn = w.find('button[data-code-action="copy"]')
      await btn.trigger('click')
      await drainMicrotasks()
      expect(execStub.mock).toHaveBeenCalledWith('copy')
      expect(document.querySelectorAll('textarea')).toHaveLength(0)
      expect(btn.classes()).toContain('copied')
    } finally {
      stub.restore()
      execStub.restore()
    }
  })

  it('copy 双失败（无 clipboard API + execCommand 抛错）→ failed 反馈态不误报成功 + 定时自恢复 + console.warn 留痕', async () => {
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const stub = stubClipboard(undefined)
    const execStub = stubExecCommand(() => {
      throw new Error('Not implemented')
    })
    try {
      const w = mountRenderer(TS_BLOCK)
      const btn = w.find('button[data-code-action="copy"]')
      await btn.trigger('click')
      await drainMicrotasks()
      expect(btn.classes()).not.toContain('copied') // 不误报成功
      expect(btn.classes()).toContain('failed') // 失败可见反馈（P2 清偿 #3）
      expect(btn.attributes('aria-label')).toBe('复制失败')
      expect(btn.attributes('title')).toBe('复制失败')
      // 自恢复：失败窗过后词条/图标还原为复制基态
      vi.advanceTimersByTime(1600)
      expect(btn.classes()).not.toContain('failed')
      expect(btn.attributes('aria-label')).toBe('复制代码')
      expect(warnSpy).toHaveBeenCalled()
    } finally {
      stub.restore()
      execStub.restore()
    }
  })

  it('download：Blob 承载代码原文 + anchor.download=snippet-1.ts（lang→ext 映射 + 块序号 1 起始）+ revoke 清理', async () => {
    const createObjectURL = vi.fn<(blob: Blob) => string>(() => 'blob:mock-url')
    const revokeObjectURL = vi.fn<(url: string) => void>()
    Object.defineProperty(URL, 'createObjectURL', { value: createObjectURL, configurable: true, writable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: revokeObjectURL, configurable: true, writable: true })
    const clickedAnchor: { current: Partial<HTMLAnchorElement> | null } = { current: null }
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      clickedAnchor.current = this
    })
    try {
      const w = mountRenderer(TS_BLOCK)
      await w.find('button[data-code-action="download"]').trigger('click')
      expect(createObjectURL).toHaveBeenCalledTimes(1)
      const blob = createObjectURL.mock.calls[0]?.[0]
      expect(blob).toBeInstanceOf(Blob)
      await expect(blob!.text()).resolves.toBe(CODE_TEXT)
      expect(clickedAnchor.current?.download).toBe('snippet-1.ts')
      expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock-url')
    } finally {
      vi.restoreAllMocks()
    }
  })

  it('download 无语言围栏 → 缺省 snippet-1.txt（序号 1 起始）', async () => {
    const createObjectURL = vi.fn<(blob: Blob) => string>(() => 'blob:mock-url')
    Object.defineProperty(URL, 'createObjectURL', { value: createObjectURL, configurable: true, writable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true, writable: true })
    const clickedAnchor: { current: Partial<HTMLAnchorElement> | null } = { current: null }
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      clickedAnchor.current = this
    })
    try {
      const w = mountRenderer('```\nplain text\n```')
      await w.find('button[data-code-action="download"]').trigger('click')
      expect(clickedAnchor.current?.download).toBe('snippet-1.txt')
    } finally {
      vi.restoreAllMocks()
    }
  })

  it('download 映射表外语言（zig）→ 回落语言串本身作扩展名 snippet-1.zig（P2 清偿 #2 消费面贯通）', async () => {
    const createObjectURL = vi.fn<(blob: Blob) => string>(() => 'blob:mock-url')
    Object.defineProperty(URL, 'createObjectURL', { value: createObjectURL, configurable: true, writable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true, writable: true })
    const clickedAnchor: { current: Partial<HTMLAnchorElement> | null } = { current: null }
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      clickedAnchor.current = this
    })
    try {
      const w = mountRenderer('```zig\nconst x = 1;\n```')
      await w.find('button[data-code-action="download"]').trigger('click')
      expect(clickedAnchor.current?.download).toBe('snippet-1.zig')
    } finally {
      vi.restoreAllMocks()
    }
  })

  it('download 文件名带块序号：document DOM 内 .code-block 序次算号（1 起始，跨 renderer 实例连续计数）', async () => {
    const createObjectURL = vi.fn<(blob: Blob) => string>(() => 'blob:mock-url')
    Object.defineProperty(URL, 'createObjectURL', { value: createObjectURL, configurable: true, writable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true, writable: true })
    const clicked: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      clicked.push(this.download)
    })
    let w1: ReturnType<typeof mountRenderer> | null = null
    let w2: ReturnType<typeof mountRenderer> | null = null
    try {
      // 同一回答两块代码（ts + zig）：序号按 document DOM 序次 1/2
      w1 = mountRenderer([TS_BLOCK, '', '```zig', 'const x = 1;', '```'].join('\n'), 'ta', true)
      const dlBtns = w1.findAll('button[data-code-action="download"]')
      expect(dlBtns).toHaveLength(2)
      await dlBtns[0]?.trigger('click')
      expect(clicked).toEqual(['snippet-1.ts'])
      await dlBtns[1]?.trigger('click')
      expect(clicked).toEqual(['snippet-1.ts', 'snippet-2.zig'])
      // 跨 renderer 实例（时间线多轮同页）：document 级连续计数，同名冲突消解（P3 清偿 #4）
      w2 = mountRenderer(TS_BLOCK, 'tb', true)
      await w2.find('button[data-code-action="download"]').trigger('click')
      expect(clicked).toEqual(['snippet-1.ts', 'snippet-2.zig', 'snippet-3.ts'])
    } finally {
      w1?.unmount()
      w2?.unmount()
      vi.restoreAllMocks()
    }
  })

  it('download 失败（Blob URL 构造抛错）→ failed 反馈态 + 定时自恢复 + console.warn 留痕（P2 清偿 #3）', async () => {
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    Object.defineProperty(URL, 'createObjectURL', {
      value: () => {
        throw new Error('blob url unavailable')
      },
      configurable: true,
      writable: true,
    })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true, writable: true })
    try {
      const w = mountRenderer(TS_BLOCK)
      const btn = w.find('button[data-code-action="download"]')
      await btn.trigger('click')
      await drainMicrotasks()
      expect(btn.classes()).toContain('failed')
      expect(btn.attributes('aria-label')).toBe('下载失败')
      expect(btn.attributes('title')).toBe('下载失败')
      // 自恢复：失败窗过后还原下载基态
      vi.advanceTimersByTime(1600)
      expect(btn.classes()).not.toContain('failed')
      expect(btn.attributes('aria-label')).toBe('下载代码')
      expect(warnSpy).toHaveBeenCalled()
    } finally {
      vi.restoreAllMocks()
    }
  })

  it('键盘可达：Enter / Space 于按钮（keydown 委托）触发 copy，与点击等价', async () => {
    const writeText = vi.fn<(text: string) => Promise<void>>().mockResolvedValue(undefined) as Mock
    const stub = stubClipboard({ writeText })
    try {
      const w = mountRenderer(TS_BLOCK)
      const btn = w.find('button[data-code-action="copy"]')
      await btn.trigger('keydown', { key: 'Enter' })
      await drainMicrotasks()
      expect(writeText).toHaveBeenCalledTimes(1)
      vi.advanceTimersByTime(1600)
      await btn.trigger('keydown', { key: ' ' })
      await drainMicrotasks()
      expect(writeText).toHaveBeenCalledTimes(2)
    } finally {
      stub.restore()
    }
  })

  it('en 界面语言：aria-label 随 locale 切换（zh-CN ↔ en-US 词表成对）', async () => {
    const w = mountRenderer(TS_BLOCK)
    expect(w.find('button[data-code-action="copy"]').attributes('aria-label')).toBe('复制代码')
    setLocale('en-US')
    await Promise.resolve()
    expect(w.find('button[data-code-action="copy"]').attributes('aria-label')).toBe('Copy code')
    expect(w.find('button[data-code-action="download"]').attributes('aria-label')).toBe('Download code')
  })
})
