/**
 * src/components/markdown/renderer.ts — AnswerRenderer 渲染纯逻辑（frontend-api.md §5 AnswerRenderer 行）。
 *
 * 通道分立：
 *   - renderAnswerMarkdown：answer_md 通道——markdown-it + DOMPurify（白名单 + §2 http/https
 *     协议白名单）+ highlight.js；[n] 引用标注 → 可点击 sup.cite（data-ref-no，与 sources
 *     ref_no 联动，REQ-003）；标题 id 由渲染器生成（OutlineAnchor 数据源，SSE/API 协议零变更）。
 *   - renderPlainMarkdown：思考链通道（v1.49 起消费面=StageThinkingDisclosure，原 ThinkingPanel）
 *     ——同一净化管线但白名单更窄（F3 收窄：无 img 无 a，reasoning 回显网页内容不构成
 *     外链图片 IP 追踪 / 钓鱼外链面），不解析 [n]（§3 thinking 行：
 *     不参与 [n] 引用解析）、不产标题 id。
 *
 * 安全：markdown-it html:false（原始 HTML 不进 token）+ DOMPurify 双层；图片/链接协议
 * 白名单 ^https?://（frontend-api.md §2，从严——页内锚 href 一并剥除，标题 id 不依赖链接）。
 */
import DOMPurify from 'dompurify'
import hljs from 'highlight.js/lib/common'
import MarkdownIt from 'markdown-it'
import type { MarkdownIt as MarkdownItType, StateCore, Token } from 'markdown-it'

export interface HeadingInfo {
  id: string
  text: string
}

export interface RenderedMarkdown {
  html: string
  headings: HeadingInfo[]
}

export interface RenderOptions {
  /** 标题 id 命名空间（多轮同页去重；如 turn id 短前缀） */
  headingPrefix?: string
  /**
   * 代码块操作钮文案（复制/下载按钮的 aria-label 与 title；i18n 由消费面注入——renderer
   * 为纯渲染逻辑不依赖 i18n 实例）。提供时 answer 通道在净化后注入代码块 chrome（头条+
   * 操作钮）；缺省不注入（渲染形态与既有契约逐字节一致）。
   */
  codeBlockLabels?: CodeBlockLabels
}

/** 代码块操作钮文案（消费面从 i18n 词表取值传入） */
export interface CodeBlockLabels {
  copy: string
  download: string
}

/**
 * 净化白名单显式收敛（markdown 输出源无 svg/mathml 需求，剥除——评审留档 P3）：
 * 覆盖 CommonMark + GFM 在 html:false 下 markdown-it 可产出的全部标签（块级 p/h1-h6/
 * blockquote/pre/ul/ol/li/table 族/hr + 行内 a/img/br/strong/em/del/s/code/sup），
 * 外加少量无害文本级标签（mark/q/sub/abbr/kbd/small/span/u）作前向余量。
 * ALLOWED_ATTR 相应核对：维持 DOMPurify 默认（href/src/alt/title/class/role 等）+
 * ADD_ATTR——本渲染源的属性面即上述集合；rel 由 afterSanitizeAttributes hook 在净化后写入，
 * 不经白名单通道。
 */
export const SANITIZE_ALLOWED_TAGS: string[] = [
  'a', 'abbr', 'blockquote', 'br', 'code', 'del', 'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'hr', 'img', 'kbd', 'li', 'mark', 'ol', 'p', 'pre', 'q', 's', 'small', 'span', 'strong',
  'sub', 'sup', 'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul',
]

const SANITIZE_OPTIONS = {
  // 评审留档 P3：显式 ALLOWED_TAGS 收敛（见 SANITIZE_ALLOWED_TAGS 注释）
  ALLOWED_TAGS: SANITIZE_ALLOWED_TAGS,
  // frontend-api.md §2：图片/链接协议白名单 ^https?://——替换默认 URI 正则后
  // javascript:/data:/相对协议/页内锚 href 全部剥除（DOMPurify 剥 URI 属性）
  ALLOWED_URI_REGEXP: /^https?:\/\//i,
  // [n] 角标所需的自定义属性（id 由净化后注入阶段写入）
  ADD_ATTR: ['data-ref-no', 'tabindex'],
}

/**
 * 思考链通道净化白名单（F3 收窄，B23 修复轮）：在正文白名单基础上去 img 与 a——
 * reasoning 回显网页内容时，img src=外链图片构成读者 IP 追踪面、a href=外链构成钓鱼面。
 * 选型说明（两案取简）：DOMPurify 对白名单外标签默认 unwrap 保文本——'a' 直接出白名单即
 * 「剥壳保文案」（链接文字保留为纯文本、零 href 出口），比「保留 a + 剥 href 属性」少一条
 * 属性级规则且无残壳节点；正文 AnswerRenderer 通道不受影响（SANITIZE_OPTIONS 原样）。
 */
const THINKING_ALLOWED_TAGS: string[] = SANITIZE_ALLOWED_TAGS.filter(
  (tag) => tag !== 'a' && tag !== 'img',
)

const THINKING_SANITIZE_OPTIONS = {
  ALLOWED_TAGS: THINKING_ALLOWED_TAGS,
  ALLOWED_URI_REGEXP: /^https?:\/\//i,
}

/**
 * 外链加固 hook（评审留档 P2）：所有 a 标签统一 rel="noopener noreferrer"——
 * DOMPurify hook 全局注册，模块初始化时一次（布尔闸防 HMR 重复注册）；hook 在该节点
 * 净化完成后执行，写入的属性不再回流白名单，无注入面。
 */
let linkHardeningInstalled = false
function installLinkHardening(): void {
  if (linkHardeningInstalled) return
  linkHardeningInstalled = true
  DOMPurify.addHook('afterSanitizeAttributes', (node) => {
    // 仅带 href 的 a（超链接本体）补 rel——href 被协议白名单剥除的残壳 a 非超链，rel 无意义
    if (node instanceof Element && node.tagName === 'A' && node.hasAttribute('href')) {
      node.setAttribute('rel', 'noopener noreferrer')
    }
  })
}
installLinkHardening()

const CITE_PATTERN = /\[(\d{1,2})\]/
const CITE_SPLIT_PATTERN = /(\[\d{1,2}\])/

function makeMarkdownIt(withCites: boolean): MarkdownItType {
  const mdit: MarkdownItType = new MarkdownIt({
    html: false, // 原始 HTML 不进 token（DOMPurify 之外的第一个防线）
    linkify: false,
    breaks: false,
    highlight(code: string, lang: string): string {
      if (lang && hljs.getLanguage(lang)) {
        try {
          return hljs.highlight(code, { language: lang, ignoreIllegals: true }).value
        } catch {
          // 高亮失败回落 markdown-it 默认转义
        }
      }
      return '' // 非字符串返回值语义 = 「未处理」→ markdown-it 走默认 escapeHtml
    },
  })

  if (withCites) {
    // [n] → 可点击角标：仅处理纯文本 token；markdown 链接语法已被 inline 切词拆为
    // link_open/text/link_close 结构，链接文案中的 [n] 落在 link 边界内——为免误伤，
    // 仅对「游离于链接结构之外」的 text token 替换（split 后逐段判定，命中段替换为
    // html_inline，其余段原样保留）。
    mdit.core.ruler.after('inline', 'cite_badges', (state: StateCore) => {
      for (const token of state.tokens) {
        if (token.type !== 'inline' || !token.children) continue
        if (!token.children.some((c: Token) => c.type === 'text' && CITE_PATTERN.test(c.content))) continue
        const children: Token[] = []
        for (const child of token.children) {
          if (child.type === 'text' && CITE_PATTERN.test(child.content)) {
            for (const part of child.content.split(CITE_SPLIT_PATTERN)) {
              const m = part.match(/^\[(\d{1,2})\]$/)
              if (m) {
                const sup = new state.Token('html_inline', '', 0)
                sup.content =
                  `<sup class="cite" data-ref-no="${m[1]}" tabindex="0" role="button">[${m[1]}]</sup>`
                children.push(sup)
              } else if (part) {
                const text = new state.Token('text', '', 0)
                text.content = part
                children.push(text)
              }
            }
          } else {
            children.push(child)
          }
        }
        token.children = children
      }
    })
  }

  return mdit
}

const answerMd = makeMarkdownIt(true)
const plainMd = makeMarkdownIt(false)

/** 标题 slug：仅保留 ASCII 字母数字（CJK 无 ASCII 时返回空串，id 由序号保唯一） */
function slugify(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 32)
}

interface HeadingHost {
  html: string
  headings: HeadingInfo[]
}

/**
 * 净化后处理（临时 DOM 不挂载文档）：
 *   1. 标题 id 注入（OutlineAnchor 数据源；只加 id 属性，不引入新内容）；
 *   2. sup.cite 补 tabindex="0"——DOMPurify 3.4.x 在自定义 ALLOWED_URI_REGEXP 时连带丢弃
 *      ADD_ATTR 中的 tabindex（隔离+组合双探针复现）；该属性值为本模块自产常量，补写无注入面。
 */
function postProcessSanitized(sanitizedHtml: string, prefix: string): HeadingHost {
  if (typeof document === 'undefined') return { html: sanitizedHtml, headings: [] }
  const host = document.createElement('div')
  host.innerHTML = sanitizedHtml
  const headings: HeadingInfo[] = []
  let index = 0
  for (const el of Array.from(host.querySelectorAll('h1,h2,h3,h4,h5,h6'))) {
    const text = (el.textContent ?? '').trim()
    const slug = slugify(text)
    const id = slug ? `${prefix}-h-${index}-${slug}` : `${prefix}-h-${index}`
    el.setAttribute('id', id)
    headings.push({ id, text })
    index += 1
  }
  for (const el of Array.from(host.querySelectorAll('sup.cite[data-ref-no]'))) {
    el.setAttribute('tabindex', '0')
  }
  const html = host.innerHTML
  host.remove()
  return { html, headings }
}

/**
 * 代码块 chrome（净化后处理第二段，与标题 id 注入同一模式——临时 DOM、自产常量标记、
 * 零净化白名单变更、零注入面；仅 answer 通道消费，thinking 通道不注入）：
 * 遍历 `pre > code`（仅块级，行内 code 不动），把 pre 包进 div.code-block 容器 + 头部条
 * （左侧语言标签、右侧复制/下载两按钮）。交互由消费面（AnswerRenderer）经事件委托处理。
 *
 * 安全边界：
 *   - 按钮内容全部为模块自产常量（内联 SVG，无任何源内容插值）；
 *   - 语言名来自 md fence 围栏（源内容），经 sanitizeCodeLang 白名单校验后才进
 *     textContent（非 HTML 插值），异常围栏串一律省略标签；
 *   - 注入发生在 DOMPurify 净化之后，不回流白名单通道。
 */

/** 语言标签白名单：仅有限字符集放行（杜绝异常围栏串进入标记）；32 字符长度帽 */
const CODE_LANG_PATTERN = /^[a-zA-Z0-9_+#-]{1,32}$/

/** 语言→扩展名映射（下载命名；键统一小写比对——缺省由消费面回落 snippet.txt） */
const LANG_EXT_MAP: Record<string, string> = {
  py: 'py', python: 'py',
  js: 'js', javascript: 'js', jsx: 'jsx',
  ts: 'ts', typescript: 'ts', tsx: 'tsx',
  json: 'json',
  bash: 'sh', sh: 'sh', shell: 'sh', zsh: 'sh',
  html: 'html', xml: 'xml',
  css: 'css', scss: 'scss', less: 'less',
  sql: 'sql',
  go: 'go', golang: 'go',
  rs: 'rs', rust: 'rs',
  java: 'java', kotlin: 'kt', kt: 'kt',
  rb: 'rb', ruby: 'rb',
  php: 'php', swift: 'swift',
  c: 'c', cpp: 'cpp', 'c++': 'cpp',
  cs: 'cs', csharp: 'cs', 'c#': 'cs',
  yaml: 'yml', yml: 'yml',
  md: 'md', markdown: 'md',
  txt: 'txt', text: 'txt', plaintext: 'txt',
  diff: 'diff', toml: 'toml', ini: 'ini',
}

/**
 * 围栏语言白名单校验：通过 → 原样返回（展示用），否则 null（标签省略）。
 * 导出供消费面（下载命名）复用同一判定。
 */
export function sanitizeCodeLang(raw: string): string | null {
  const lang = raw.trim()
  return CODE_LANG_PATTERN.test(lang) ? lang : null
}

/** 语言→扩展名（键小写归一）：命中映射表用映射值；未命中回落白名单通过的语言串本身
 *  （小写归一——CODE_LANG_PATTERN 不含 `.`/`/`，作扩展名无路径风险，评审 P2 #2）；
 *  白名单越界/空返回 null——消费面回落 snippet.txt */
export function extForLang(lang: string): string | null {
  const key = lang.trim().toLowerCase()
  const mapped = LANG_EXT_MAP[key]
  if (mapped !== undefined) return mapped
  return sanitizeCodeLang(key)
}

/** 从 code 元素提取 language-* 围栏语言（白名单校验后返回；无/非法返回 null） */
export function codeLangOf(codeEl: Element): string | null {
  for (const cls of Array.from(codeEl.classList)) {
    if (cls.startsWith('language-')) return sanitizeCodeLang(cls.slice('language-'.length))
  }
  return null
}

/** 操作钮内联 SVG（模块自产常量——stroke 属性内联自持，不依赖全局图标类） */
export const CODE_BLOCK_ICONS = {
  copy:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<rect x="9" y="9" width="11" height="11" rx="2"/>' +
    '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
  copied:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<polyline points="20 6 9 17 4 12"/></svg>',
  download:
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>' +
    '<polyline points="7 10 12 15 17 10"/><line x1="12" y1="3" x2="12" y2="15"/></svg>',
  fail:
    // 失败反馈态图标（叉形——模块自产常量，零源内容插值面；复制/下载失败共用）
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<circle cx="12" cy="12" r="9"/><line x1="15" y1="9" x2="9" y2="15"/>' +
    '<line x1="9" y1="9" x2="15" y2="15"/></svg>',
} as const

function makeActionButton(action: 'copy' | 'download', label: string): HTMLButtonElement {
  const btn = document.createElement('button')
  btn.type = 'button'
  btn.className = 'code-block-btn'
  btn.dataset.codeAction = action
  btn.setAttribute('aria-label', label)
  btn.setAttribute('title', label)
  btn.setAttribute('data-testid', `code-${action}`)
  btn.innerHTML = action === 'copy' ? CODE_BLOCK_ICONS.copy : CODE_BLOCK_ICONS.download // 自产常量
  return btn
}

function injectCodeBlockChrome(html: string, labels: CodeBlockLabels): string {
  if (typeof document === 'undefined') return html
  const host = document.createElement('div')
  host.innerHTML = html
  for (const pre of Array.from(host.querySelectorAll('pre'))) {
    const code = pre.querySelector(':scope > code')
    if (!code) continue
    const wrapper = document.createElement('div')
    wrapper.className = 'code-block'
    pre.replaceWith(wrapper)
    const bar = document.createElement('div')
    bar.className = 'code-block-bar'
    const lang = codeLangOf(code)
    if (lang !== null) {
      const tag = document.createElement('span')
      tag.className = 'code-block-lang'
      tag.textContent = lang // textContent 承载（白名单校验后的围栏语言），零 HTML 插值
      bar.appendChild(tag)
    }
    const actions = document.createElement('div')
    actions.className = 'code-block-actions'
    actions.appendChild(makeActionButton('copy', labels.copy))
    actions.appendChild(makeActionButton('download', labels.download))
    bar.appendChild(actions)
    wrapper.appendChild(bar)
    wrapper.appendChild(pre)
  }
  const out = host.innerHTML
  host.remove()
  return out
}

/** answer 通道：markdown-it 渲染 → DOMPurify 净化 → 标题 id 注入（锚点定位目标；
 *  headings 上抛消费面已随「锚点只保留用户问题」（2026-11-14 修复项③）移除）；
 *  提供 codeBlockLabels 时再注入代码块 chrome（复制/下载操作面，净化后自产标记） */
export function renderAnswerMarkdown(source: string, options: RenderOptions = {}): RenderedMarkdown {
  const prefix = options.headingPrefix ?? 'a'
  // DOMPurify 3.4 返回类型 string | TrustedHTML（TrustedTypes 环境）——统一归一为 string
  const sanitized = String(DOMPurify.sanitize(answerMd.render(source), SANITIZE_OPTIONS))
  const { html, headings } = postProcessSanitized(sanitized, prefix)
  const labels = options.codeBlockLabels
  return { html: labels ? injectCodeBlockChrome(html, labels) : html, headings }
}

/** thinking 通道：收窄白名单（F3——无 img 无 a）；不解析 [n]、不产标题 id（§3 thinking 行口径） */
export function renderPlainMarkdown(source: string): RenderedMarkdown {
  const sanitized = String(DOMPurify.sanitize(plainMd.render(source), THINKING_SANITIZE_OPTIONS))
  return { html: sanitized, headings: [] }
}
