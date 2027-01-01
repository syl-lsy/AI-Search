# src — 应用源码（视图/状态/传输/契约）

> 上级：[卡](../AGENTS.md)｜根级：[根](../../AGENTS.md)｜优先级：根级铁律>本卡>上级约定

## 目录
| 路径 | 职责 |
|---|---|
| main.ts | 薄入口：createApp+Pinia+Router+i18n，引 styles/index.css、hljs-theme.css |
| App.vue | 布局壳：侧栏（最近对话/折叠 240→56px/区头筛选/命令面板+快捷键）/顶栏（按路由：导出 Markdown、分享链接）/RouterView/ToastHost/sprite；`<1080px` 收抽屉 |
| vite-env.d.ts | ImportMetaEnv 声明（`VITE_API_BASE_URL`；env 经此取字面型、不断言） |
| api/ | REST 唯一出口 [卡](api/AGENTS.md) |
| sse/ | SSE 传输唯一出口 [卡](sse/AGENTS.md) |
| stores/ | Pinia setup stores [卡](stores/AGENTS.md) |
| views/ | 页：HomeView /、AnswerView /thread/:threadId、LibraryView /library、ThreadsView /threads、MemoryView /memory [卡](views/AGENTS.md) |
| components/ | 按 feature 分组 [卡](components/AGENTS.md) |
| types/ | api.d.ts 契约静态镜像 [卡](types/AGENTS.md) |
| router/ | 5 条懒加载路由 [卡](router/AGENTS.md) |
| i18n/ | zh-CN/en-US 词表/实例 [卡](i18n/AGENTS.md) |
| mocks/ | 开发期/测试 fixture [卡](mocks/AGENTS.md) |
| composables/ | toast/theme/mediaQuery/answerScroll/infiniteScroll [卡](composables/AGENTS.md) |
| constants/ | ui/errors/imageAttach [卡](constants/AGENTS.md) |
| utils/ | guards/展示投影/导出/图片压缩 [卡](utils/AGENTS.md) |
| styles/ | tokens.css（视觉权威）+index.css+hljs-theme.css [卡](styles/AGENTS.md) |

## 硬规则
1. **分层单向依赖**：views 取数/生命周期→stores 状态（经 api/sse）→组件只消费 store 行投影、交互向上 emit；`sse/turnStream.ts` 不 import store；组件与 store 禁裸 fetch、散写 URL。
2. **样式**：只用 `styles/tokens.css` 变量与 Tailwind 映射（禁字面量色值）；UI 自绘不引第三方库；入口 `styles/index.css`（tokens 先于 `@tailwind` import）。
3. **无类型边界纪律**（frontend-api §8.9）：禁 `as` 双重断言与 `@ts-ignore`（豁免 `@ts-expect-error`+理由）；localStorage/JSON.parse/拦截器返回先经 `utils/guards.ts` 收窄；`defineProps`/`defineEmits` 类型式声明；三方无类型写本地 `.d.ts`。
4. **契约锚点**：文件头标 `frontend-api.md §N` 与 REQ 编号，改前先读；字段/枚举变更与 `docs/contract/*`、`types/api.d.ts` 同批同步。
5. 安全/密钥、配置三分法、TDD+80% 门禁、git 分工、命令根跑、文档巡检按根级 [../../AGENTS.md](../../AGENTS.md)。

## 约定
- 文案走 `$t()`（见 i18n 卡）；错误提示直呈服务端 `message`。
- 主题：`prefs.theme` → `composables/theme.ts` 写 `document.documentElement.dataset.theme`；首帧预置见 [public](../public/AGENTS.md)。
- 断点/滚动：`<1080px` 侧栏抽屉、`<720px` 锚点隐藏；阈值见 `composables/answerScroll.ts` 与 `constants/ui.ts`。
- 无痕：`prefs.incognito` → 顶栏常驻开关/横幅（common）+提交注入归 turnStore。
