# views — 5 个页面（取数与生命周期编排层）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 契约：[frontend-api.md §1](../../../docs/contract/frontend-api.md)、[§5](../../../docs/contract/frontend-api.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 路由 | 职责 |
|---|---|---|
| `HomeView.vue` | `/` | 首屏 SearchCard 大卡 + 推荐问题卡 + 输入推荐面板（query<2 热门池 / ≥2 防抖历史前 5）；提交 POST /threads 后跳 `/thread/{id}` |
| `AnswerView.vue` | `/thread/:threadId` | 线程骨架：进入 GET /threads/{id} → 逐轮 reconcile → running/queued 轮 subscribe；切走 closeStream；编排追问/复刻/重新生成/编辑查询/来源定位/溯源下钻；滚动三件套 + [n] 引用联动 |
| `ThreadsView.vue` | `/threads` | 会话页：limit=50 首屏 + 触底无限加载；三态视图 radio + mode chips + 标题搜索（250ms 防抖）+ 逐日分组；批量勾选与批量动作；行级三点菜单；内嵌 SearchCard |
| `LibraryView.vue` | `/library` | 知识库管理：飞书导入任务卡 → 拖拽上传/URL 收藏 → 六态文档表（步进条/parse_meta/failed 重试）→ 页码分页；删除级联确认 |
| `MemoryView.vue` | `/memory` | 记忆管理：开关区三 Toggle + 画像卡 + 冲突区 + 条目列表；P1 模态编排（添加/编辑/画像编辑/删除确认/清空确认/导出）；403001 写入口禁用投影 |

## 硬规则
1. **页面负责取数与生命周期**：进入 reconcile + subscribe、卸载 closeStream、store 动作编排、错误 toast（服务端 message）；子组件只消费 store / emit。
2. **threadId 校验**：路由参数经 `utils/guards.isUuid` 收窄后才进 API（AnswerView `answerThreadId` computed）；路由层不做重定向语义；非法参数不触发导出/分享。
3. **流式增量呈现、终态以 REST 为准源**：运行中轮保留流式增量，不得被 2.5 `answer_md` 空串覆盖（后端 answer_md 仅终态落库）。
4. 无痕（`prefs.incognito`）与 `onConflict` 注入由 turnStore 统一携带，视图不散拼请求体。
5. 路由切换：AnswerView `onUnmounted → closeStream(turnId)`；同一 turnId 至多一条活跃 SSE 连接（注册表在 `sse/turnStream.ts`）。
6. 错误分支判据：`constants/errors.ts` 具名码常量 + `api/memory.ts` 头注：400001 双语义（PII 直拒 message 契约钉值）/403001/404001/409004 等。
7. 安全与密钥、配置三分法、TDD 与覆盖率门禁、git 分工、命令从仓库根跑、文档巡检——按根级 [../../../AGENTS.md](../../../AGENTS.md)。

## 改动流程
- 新交互：查 `frontend-api.md` §1/§5 对应行是否已冻结 → 组件 emit → 本层编排 → store 动作 → component/integration 测试。
- 页面级状态（分页、筛选、模态开关）留在 view；跨页共享状态进 store。
