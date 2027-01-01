# components — 按 feature 分组的展示组件

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 契约：[../../../docs/contract/frontend-api.md](../../../docs/contract/frontend-api.md) §5
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 子目录 | 职责 | 卡 |
|---|---|---|
| `answer/` | 答案页轮块与交互件（18 文件：TurnBlock、Timeline、AnswerActions、ApprovalSheet、ArtifactPanel、SourcePanel 等） | [answer/AGENTS.md](answer/AGENTS.md) |
| `common/` | 全站通用件：CommandPalette、HitlSheet、ThemeSwitcher、ToastHost、UiTooltip、无痕开关/横幅 | [common/AGENTS.md](common/AGENTS.md) |
| `markdown/` | 渲染管线：renderer.ts（markdown-it + DOMPurify + hljs）、renderThrottle.ts、AnswerRenderer.vue | [markdown/AGENTS.md](markdown/AGENTS.md) |
| `library/` | 知识库管理面：FeishuImportJobs、DocStatusStepper、KbDeleteConfirmModal、KbDocPagination | [library/AGENTS.md](library/AGENTS.md) |
| `memory/` | 记忆管理面：开关卡、条目卡、冲突卡、添加/编辑/画像编辑/清空确认弹窗、导出钮 | [memory/AGENTS.md](memory/AGENTS.md) |
| `search/` | SearchCard（提问输入卡，三处复用）、HomeSuggestions、ModelSelect | [search/AGENTS.md](search/AGENTS.md) |
| `threads/` | ThreadModal（通用居中壳）、ThreadActionMenu、ViewFilterRadio | [threads/AGENTS.md](threads/AGENTS.md) |
| `icons/` | AppIconSprite（symbol 库）+ UiIcon（引用助手） | [icons/AGENTS.md](icons/AGENTS.md) |

根目录仅有 `.gitkeep` 占位，组件按 feature 分子目录。

## 硬规则
1. **组合件而非容器**：组件数据来自 store 行投影（或父级 props），除 `ModelSelect`（自调 `api/models.ts`）外不直接取数；交互事件向上 `emit`，编排归 views。
2. **无空区块**：无数据/无内容区块整块不渲染（followups 空、无图、`has_artifacts=false` 等），不渲染空壳占位。
3. **样式**：严格用 `styles/tokens.css` 变量与组件基类（`.badge-*` `.chip` `.btn` `.icon` `.stroke` 等），禁字面量色值、禁引第三方 UI 库。
4. **文件头是契约锚点**：每组件文件头注明 `frontend-api.md §N` 与 REQ 编号、数据源、边界口径；改动前必读，先补 `test/component/` 用例再实现。
5. **安全**：外部/语料文本一律纯文本插值（Vue 已转义）或经 DOMPurify 净化（markdown 渲染层）；禁 `v-html` 直渲未净化内容（含 KB 语料、记忆 text_head、画像）。
6. **通用壳 + 业务皮分离**：`HitlSheet` 只承载壳机制，业务实例 `ApprovalSheet` 经 slot 注入；`ThreadModal` 只承载壳（关闭通道/role），焦点返还归调用方。
7. 安全与密钥、TDD 与覆盖率门禁、git 分工、命令从仓库根跑、文档巡检——按根级 [../../../AGENTS.md](../../../AGENTS.md)。
