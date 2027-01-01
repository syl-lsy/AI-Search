# components/answer — 答案页轮块与交互组件

> 上级：[../AGENTS.md](../AGENTS.md)｜域总纲：[../../../AGENTS.md](../../../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 契约：[frontend-api.md §5](../../../../docs/contract/frontend-api.md)、[api.md §7](../../../../docs/contract/api.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `TurnBlock.vue` | 单轮总装（气泡/徽标/Timeline/答案/操作行/followups）；上抛 edit-question/rerun/sources/follow/regenerate/kb-image-open |
| `Timeline.vue` | stage 状态机投影（四态+subagents）；阶段行列序号+名称；生成中展开、终态折叠 |
| `StageThinkingDisclosure.vue` | 阶段折叠思考链（默认折叠、打字机）；走 `renderPlainMarkdown`，不解析 [n] |
| `AnswerActions.vue` | 底部操作行（复制/分享/反馈/复刻/来源/导出/重新生成）；反馈乐观 UI 归 store |
| `QuestionHoverActions.vue` | 问题 hover/focus（编辑查询→预填追问框、复制查询） |
| `SourcePanel.vue` | 来源面板（按轮分组、[n] 联动定位高亮）；direct 轮不出组 |
| `FollowupChips.vue` | 后续提问建议（非空才渲染；≤5 条、过滤空串）；点击 emit follow |
| `ImageCardRow.vue` | images 卡片行（web 外链 / `origin:"kb"` 同源分支；无图不渲染；失败静默） |
| `SnapshotModal.vue` | 来源快照预览（DOMPurify 后文本插值；外链过 isHttpUrl） |
| `ApprovalSheet.vue` | KB 门审批弹层业务皮（HitlSheet；预览纯展示、禁 v-html、note ≤500） |
| `ApprovalRecall.vue` | 已裁决审批回看折叠条（默认收起、不进导出；no_hit 不显示） |
| `ArtifactPanel.vue` | 产物面板（只读、download_path 锚点下载；无产物不渲染） |
| `KbChunkDrilldown.vue` | KB 溯源下钻弹窗（文档面+切片面；原文文本插值） |
| `GeneratedFileZone.vue` | 轮级「生成文件」区（生成中/单文件/多文件/失败四态） |
| `MemoryAppliedBadge.vue` | 命中记忆胶囊（memory_hits 非空才挂载；展开显示类别/通道/摘要/分数） |
| `IncognitoTurnBanner.vue` | 轮级无痕提示条（incognito=true） |
| `OutlineAnchor.vue` | 右侧导航锚点（h2 id 联动、aria-current、<720px 隐藏） |
| `ScrollToBottomFab.vue` | 滚动到底部悬浮钮（距底超一视口高显示；点击 resumeViaFab） |

## 硬规则
1. 数据=turnStore 行投影；组件零网络/零 store 写；交互 emit 由 AnswerView 编排。
2. `[n]` 联动：`AnswerRenderer` 抛 `cite(refNo)` → AnswerView 驱动 SourcePanel 按 ref_no 定位高亮（REQ-003）。
3. 预览/摘录类纯文本插值（禁 `v-html`）；markdown 走 DOMPurify + http/https 白名单（见 [../markdown/AGENTS.md](../markdown/AGENTS.md)）。
4. `Timeline` 的 v-for key 用 `segId`（regenerate 追加 write 段不撞键）。
5. 文件头的契约行与 REQ 编号是冻结消费面；改动先读头注并补 `test/component/` 用例。
