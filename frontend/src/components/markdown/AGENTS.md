# components/markdown — 答案 markdown 渲染管线

> 上级：[../AGENTS.md](../AGENTS.md)｜域总纲：[../../../AGENTS.md](../../../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `renderer.ts` | 两通道：`renderAnswerMarkdown`（markdown-it+DOMPurify 白名单+http/https 协议白名单+highlight.js；`[n]`→`sup.cite`；生成标题 id）；`renderPlainMarkdown`（无 img 无 a、不解析 [n]、不产标题 id，供思考链） |
| `renderThrottle.ts` | 重解析限频（≤70ms 一批，leading+trailing） |
| `AnswerRenderer.vue` | 渲染组件：限频重解析；点击 cite 上抛 `cite(refNo)` 与 SourcePanel 联动 |

## 硬规则
1. **消毒铁律**：markdown 必须过 DOMPurify（标签白名单 + 协议白名单 `^https?://`），链接补 `rel="noopener noreferrer"`；`data:` 不放宽 markdown 层（CSP `img-src ... data:` 仅服务 Vue 绑定的本机附图预览）。
2. 思考链/非答案文本走 `renderPlainMarkdown`，不走答案通道。
3. 渲染节奏遵守 streaming-buffer 规范：合帧/断线续传由 `sse/turnStream.ts` 管，本层只做限频重解析。
4. 改白名单/协议须同步 `index.html` CSP 与 `docs/contract/frontend-api.md` §2/§6，并补 `test/unit/markdown-render.test.ts`。
