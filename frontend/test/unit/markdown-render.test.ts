/**
 * test/unit/markdown-render.test.ts — AnswerRenderer 渲染纯逻辑（frontend-api.md §5 AnswerRenderer 行）。
 *
 * 锁死口径：
 *   - markdown-it + DOMPurify（白名单 + §2 http/https 协议白名单）+ highlight.js；
 *   - [n] 引用标注 → 可点击 sup（data-ref-no），与 sources 面板 ref_no 联动（REQ-003）；
 *   - TOC 锚点：标题 id 由渲染器生成（OutlineAnchor 数据源，frontend-api.md §5）；
 *   - thinking 渲染通道不解析 [n]、不产标题 id（§3 thinking 行：不参与 [n] 引用解析）。
 */
import { describe, expect, it } from 'vitest'

import {
  codeLangOf,
  extForLang,
  renderAnswerMarkdown,
  renderPlainMarkdown,
  SANITIZE_ALLOWED_TAGS,
  sanitizeCodeLang,
} from '@/components/markdown/renderer'
import type { CodeBlockLabels } from '@/components/markdown/renderer'

describe('renderAnswerMarkdown（answer 通道）', () => {
  it('基础 markdown → 安全 HTML（标题/段落/列表/表格）', () => {
    const { html } = renderAnswerMarkdown('# 标题\n\n正文段落\n\n- 甲\n- 乙\n\n| A | B |\n|---|---|\n| 1 | 2 |')
    expect(html).toContain('<h1')
    expect(html).toContain('正文段落')
    expect(html).toContain('<li>甲</li>')
    expect(html).toContain('<table>')
  })

  it('标题 id：headingPrefix + 序号（+ASCII slug）生成，中文纯标题无 ASCII 时仅前缀+序号（OutlineAnchor 数据源）', () => {
    const { html, headings } = renderAnswerMarkdown('## 分层关系\n\n正文\n\n## How to choose\n\n正文', {
      headingPrefix: 't1',
    })
    expect(headings).toHaveLength(2)
    expect(headings[0]).toMatchObject({ id: 't1-h-0', text: '分层关系' })
    expect(headings[1]?.id).toBe('t1-h-1-how-to-choose')
    expect(html).toContain(`id="${headings[0]?.id}"`)
    expect(html).toContain(`id="${headings[1]?.id}"`)
  })

  it('[n] 引用标注 → sup.cite[data-ref-no]（与 sources ref_no 联动；属性顺序无关断言）', () => {
    const { html } = renderAnswerMarkdown('动态扇出 [1] 与静态分支 [12] 组合。')
    expect((html.match(/<sup class="cite"[^>]*>\[1\]<\/sup>/g) ?? []).join('')).toMatch(
      /class="cite"/,
    )
    expect(html).toContain('data-ref-no="1"')
    expect(html).toContain('data-ref-no="12"')
    expect(html).toContain('tabindex="0"')
    expect(html).toContain('role="button"')
    expect(html).toContain('[1]</sup>')
    expect(html).toContain('[12]</sup>')
  })

  it('markdown 链接语法中的 [n] 不误伤（link_open/close 之间的文本不二次处理）', () => {
    const { html } = renderAnswerMarkdown('[1](https://example.com) 与 [文档](https://example.com/doc)')
    expect(html).toContain('href="https://example.com"')
    // 行内链接文本/URL 不产生 sup.cite
    expect(html).not.toContain('data-ref-no')
  })

  it('代码块：highlight.js 高亮（语言命中产出 hljs token span）', () => {
    const { html } = renderAnswerMarkdown('```ts\nconst a: number = 1\n```')
    expect(html).toContain('hljs-keyword')
  })

  it('代码块：未知语言不炸（回落转义文本）', () => {
    const { html } = renderAnswerMarkdown('```notalang\nconst a = 1\n```')
    expect(html).toContain('const a = 1')
  })

  it('XSS 防线：原始 HTML 被转义为文本（html:false 第一道防线），不可执行', () => {
    const { html } = renderAnswerMarkdown('<script>alert(1)</script>正文<img src=x onerror=alert(2)>')
    expect(html).toContain('&lt;script&gt;')
    expect(html).not.toContain('<script')
    expect(html).not.toContain('<img')
  })

  it('协议白名单（§2 ^https?://）：javascript:/data:text/html 被 markdown-it validateLink 拒渲染为链接（降级纯文本）', () => {
    const { html } = renderAnswerMarkdown(
      '[点我](javascript:alert(1)) 与 ![图](data:text/html;base64,xxx) 与 [好链](https://example.com)',
    )
    expect(html).not.toContain('href="javascript:')
    expect(html).not.toContain('<img')
    expect(html).toContain('href="https://example.com"')
  })

  it('协议白名单第二层：data:image/png 通过 markdown-it 但被 DOMPurify ^https?:// 剥除 href', () => {
    const { html } = renderAnswerMarkdown('[bad](data:image/png;base64,aaa)')
    expect(html).not.toContain('href="data:')
    expect(html).not.toContain('<a ')
  })

  it('正文内相对锚链接按协议白名单剥除 href（M1 口径从严；标题 id 保留）', () => {
    const { html } = renderAnswerMarkdown('## 章节\n\n[跳转](#section)')
    expect(html).toContain('id=')
    expect(html).not.toContain('href="#')
  })

  it('外链统一 rel="noopener noreferrer"（DOMPurify afterSanitizeAttributes hook，模块级注册一次）', () => {
    const { html } = renderAnswerMarkdown('[外链一](https://example.com/a) 与 [外链二](https://example.com/b)')
    expect((html.match(/rel="noopener noreferrer"/g) ?? []).length).toBe(2)
  })

  it('F3 收窄：thinking 通道链接剥壳保文案（a 不在思考链白名单——钓鱼外链面摘除；正文通道不受影响）', () => {
    const { html } = renderPlainMarkdown('模型引用了 [点此查看](https://evil.example) 一段内容')
    expect(html).not.toContain('<a ')
    expect(html).not.toContain('href')
    expect(html).toContain('点此查看') // 链接文案保留为纯文本（DOMPurify unwrap 保子节点）
    // 正文通道不动（对照）：a 仍可渲染
    expect(renderAnswerMarkdown('[正常链接](https://example.com)').html).toContain('<a ')
  })

  it('F3 收窄：thinking 通道不产 img（外链图片 = IP 追踪面；正文通道 img 保留不变）', () => {
    const { html } = renderPlainMarkdown('网页里有 ![](https://evil.example/x.png) 一张图')
    expect(html).not.toContain('<img')
    expect(html).not.toContain('https://evil.example')
    // 正文通道不动（对照）：img 仍可渲染
    expect(renderAnswerMarkdown('![](https://example.com/ok.png)').html).toContain('<img')
  })

  it('F3：javascript: 协议载荷在思考链通道中和（无 a 无 href；markdown-it validateLink 拒后落转义文本）', () => {
    const { html } = renderPlainMarkdown('[x](javascript:alert(1))')
    expect(html).not.toContain('<a')
    expect(html).not.toContain('href=')
    expect(html).not.toContain('<script')
  })

  it('F3：onerror 载荷在思考链通道中和（html:false 转义 + 白名单收窄双层防线）', () => {
    const { html } = renderPlainMarkdown('<img src=x onerror=alert(1)>')
    expect(html).not.toContain('<img')
    expect(html).toContain('&lt;img') // 原始 HTML 被转义为纯文本（第一道防线 html:false）
  })

  it('ALLOWED_TAGS 显式收敛：文本级标签白名单（markdown 输出无 svg/mathml 需求，剥除）', () => {
    expect(SANITIZE_ALLOWED_TAGS).toContain('a')
    expect(SANITIZE_ALLOWED_TAGS).toContain('sup')
    expect(SANITIZE_ALLOWED_TAGS).toContain('table')
    expect(SANITIZE_ALLOWED_TAGS).toContain('img')
    expect(SANITIZE_ALLOWED_TAGS).not.toContain('svg')
    expect(SANITIZE_ALLOWED_TAGS).not.toContain('math')
    expect(SANITIZE_ALLOWED_TAGS).not.toContain('script')
    expect(SANITIZE_ALLOWED_TAGS).not.toContain('iframe')
    expect(SANITIZE_ALLOWED_TAGS).not.toContain('form')
    expect(SANITIZE_ALLOWED_TAGS).not.toContain('style')
  })
})

describe('renderPlainMarkdown（thinking 通道）', () => {
  it('不解析 [n]、不产标题 id（§3：thinking 不参与 [n] 引用解析）', () => {
    const { html, headings } = renderPlainMarkdown('## 思考点\n\n先看 [1] 再看 [2]')
    expect(headings).toHaveLength(0)
    expect(html).not.toContain('data-ref-no')
    expect(html).not.toContain('<sup')
    expect(html).toContain('[1]')
    expect(html).toContain('[2]')
  })

  it('同样过 DOMPurify 白名单', () => {
    const { html } = renderPlainMarkdown('<script>alert(1)</script>思考内容')
    expect(html).not.toContain('<script')
    expect(html).toContain('思考内容')
  })
})

describe('代码块 chrome 注入（净化后处理——复制/下载操作面，仅 answer 通道消费）', () => {
  const LABELS = { copy: '复制代码', download: '下载代码' }

  it('块级代码注入 wrapper+头条+两按钮（自产常量标记；pre 包进 .code-block，代码文本逐字保全）', () => {
    const { html } = renderAnswerMarkdown('```ts\nconst a = 1\n```', { codeBlockLabels: LABELS })
    const host = document.createElement('div')
    host.innerHTML = html
    const wrapper = host.querySelector('.code-block')
    expect(wrapper).not.toBeNull()
    expect(wrapper?.querySelector('.code-block-bar')).not.toBeNull()
    expect(wrapper?.querySelector('pre > code')?.textContent).toBe('const a = 1\n')
    const btns = Array.from(wrapper?.querySelectorAll('button[data-code-action]') ?? [])
    expect(btns.map((b) => b.getAttribute('data-code-action'))).toEqual(['copy', 'download'])
    // 按钮为自产内容：type=button + 内联 svg 图标，按钮内零源代码文本（零源内容插值面）
    for (const b of btns) {
      expect(b.getAttribute('type')).toBe('button')
      expect(b.textContent).toBe('')
      expect(b.querySelector('svg')).not.toBeNull()
    }
    // aria-label/title 来自消费面注入的词条文案（i18n 由 RenderOptions.codeBlockLabels 承载）
    expect(btns[0]?.getAttribute('aria-label')).toBe('复制代码')
    expect(btns[0]?.getAttribute('title')).toBe('复制代码')
    expect(btns[1]?.getAttribute('aria-label')).toBe('下载代码')
    expect(btns[1]?.getAttribute('title')).toBe('下载代码')
  })

  it('语言标签：合法围栏语言展示（白名单 [a-zA-Z0-9_+#-]），异常围栏串与无语言一律省略标签', () => {
    const ok = document.createElement('div')
    ok.innerHTML = renderAnswerMarkdown('```c++\nint x;\n```', { codeBlockLabels: LABELS }).html
    expect(ok.querySelector('.code-block-lang')?.textContent).toBe('c++')

    const badTag = document.createElement('div')
    badTag.innerHTML = renderAnswerMarkdown('```<img>\nx\n```', { codeBlockLabels: LABELS }).html
    expect(badTag.querySelector('.code-block-lang')).toBeNull()

    const badChars = document.createElement('div')
    badChars.innerHTML = renderAnswerMarkdown('```ev!l\nx\n```', { codeBlockLabels: LABELS }).html
    expect(badChars.querySelector('.code-block-lang')).toBeNull()

    const noLang = document.createElement('div')
    noLang.innerHTML = renderAnswerMarkdown('```\nx\n```', { codeBlockLabels: LABELS }).html
    expect(noLang.querySelector('.code-block-lang')).toBeNull()
    // 无语言时按钮仍在（下载名由消费面回落 snippet.txt）
    expect(noLang.querySelectorAll('button[data-code-action]')).toHaveLength(2)
  })

  it('sanitizeCodeLang 白名单（直接单测）：有限字符集放行、越界/超长拒收', () => {
    expect(sanitizeCodeLang('ts')).toBe('ts')
    expect(sanitizeCodeLang('c++')).toBe('c++')
    expect(sanitizeCodeLang('c#')).toBe('c#')
    expect(sanitizeCodeLang('objective-c')).toBe('objective-c')
    expect(sanitizeCodeLang('<img>')).toBeNull()
    expect(sanitizeCodeLang('ev!l')).toBeNull()
    expect(sanitizeCodeLang('java script')).toBeNull()
    expect(sanitizeCodeLang('')).toBeNull()
    expect(sanitizeCodeLang('a'.repeat(33))).toBeNull()
  })

  it('codeLangOf：从 code 元素 language-* 类提取（白名单后返回）；无类返回 null', () => {
    const el = document.createElement('code')
    el.className = 'language-ts hljs'
    expect(codeLangOf(el)).toBe('ts')
    el.className = 'language-&lt;img&gt;'
    expect(codeLangOf(el)).toBeNull()
    el.className = 'hljs'
    expect(codeLangOf(el)).toBeNull()
  })

  it('词条含引号/尖括号时属性仍安全（setAttribute→innerHTML 序列化转义链：零属性逃逸零新节点）', () => {
    // 消费面 i18n 词条正常不携带此类字符；本用例以敌意词条锁死序列化安全链——
    // 词条走 setAttribute（值域任意安全），序列化时引号/尖括号必转义，不产生属性逃逸或注入节点
    const hostile: CodeBlockLabels = {
      copy: '_he said_" <img src=x onerror=alert(1)>',
      download: '下载</button><script>alert(1)</script>',
    }
    const { html } = renderAnswerMarkdown('```ts\nconst a = 1\n```', { codeBlockLabels: hostile })
    // 序列化产物中敌意载荷必为转义文本，不出现可解析的新标签
    expect(html).not.toContain('<img')
    expect(html).not.toContain('<script')
    const host = document.createElement('div')
    host.innerHTML = html
    const btns = Array.from(host.querySelectorAll('button[data-code-action]'))
    expect(btns).toHaveLength(2) // 无注入产生的额外节点
    expect(btns.map((b) => b.getAttribute('data-code-action'))).toEqual(['copy', 'download'])
    // aria-label 逐字保真（引号/尖括号经序列化转义后 getAttribute 往返还原原文）
    expect(btns[0]?.getAttribute('aria-label')).toBe(hostile.copy)
    expect(btns[1]?.getAttribute('aria-label')).toBe(hostile.download)
  })

  it('extForLang 映射（下载命名）：命中/别名归一；映射表外白名单语言回落语言串本身（小写归一）；越界/空仍 null', () => {
    expect(extForLang('py')).toBe('py')
    expect(extForLang('python')).toBe('py')
    expect(extForLang('bash')).toBe('sh')
    expect(extForLang('ts')).toBe('ts')
    expect(extForLang('c++')).toBe('cpp')
    expect(extForLang('rust')).toBe('rs')
    // 映射表外（P2 清偿 #2）：白名单通过的语言串本身作扩展名——[a-zA-Z0-9_+#-] 不含 . 与 /，
    // 无路径风险；小写归一（fence 语言大小写混排归一为小写扩展名）
    expect(extForLang('zig')).toBe('zig')
    expect(extForLang('scala')).toBe('scala')
    expect(extForLang('vue')).toBe('vue')
    expect(extForLang('dart')).toBe('dart')
    expect(extForLang('lua')).toBe('lua')
    expect(extForLang('r')).toBe('r')
    expect(extForLang('matlab')).toBe('matlab')
    expect(extForLang('Zig')).toBe('zig')
    expect(extForLang(' Zig ')).toBe('zig')
    // 白名单越界/空：仍 null（消费面回落 snippet.txt）
    expect(extForLang('ev!l')).toBeNull()
    expect(extForLang('')).toBeNull()
  })

  it('行内 code 不受影响（零 chrome 注入）', () => {
    const { html } = renderAnswerMarkdown('行内 `const a = 1` 代码。', { codeBlockLabels: LABELS })
    expect(html).not.toContain('code-block')
    expect(html).toContain('<code>')
  })

  it('无代码块时零改动（有无 codeBlockLabels 渲染逐字节一致）', () => {
    const src = '# 标题\n\n段落 [1]。'
    const withLabels = renderAnswerMarkdown(src, { headingPrefix: 't1', codeBlockLabels: LABELS })
    const without = renderAnswerMarkdown(src, { headingPrefix: 't1' })
    expect(withLabels.html).toBe(without.html)
    expect(withLabels.headings).toEqual(without.headings)
  })

  it('两通道分立：answer 通道有钮 / thinking 通道不动（renderPlainMarkdown 零 chrome）', () => {
    const src = '```ts\nconst a = 1\n```'
    expect(renderAnswerMarkdown(src, { codeBlockLabels: LABELS }).html).toContain(
      'data-code-action="copy"',
    )
    const plain = renderPlainMarkdown(src)
    expect(plain.html).not.toContain('data-code-action')
    expect(plain.html).not.toContain('code-block')
    // 高亮 span 会打断连续文本——代码内容保全以 textContent 断言
    const host = document.createElement('div')
    host.innerHTML = plain.html
    expect(host.querySelector('code')?.textContent).toBe('const a = 1\n')
  })
})
