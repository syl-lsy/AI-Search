# stores — Pinia setup stores（状态机与对账）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 契约：[frontend-api.md §4](../../../docs/contract/frontend-api.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `turn.ts` | 核心 store（最大）：当前线程 turns 映射、SSE 事件状态机（`applyEvent` 为 SSE 事件唯一入口）、`reconcile()` REST 对账、`sendFeedback`/`regenerate`、approval 状态机（awaiting/decideApproval/已裁决重放门）、`generatingThreadIds` |
| `threadList.ts` | 线程列表：分页/筛选/搜索/视图态、recent 侧栏独立投影、suggestPool 缓存、行级管理动作（乐观更新+失败回滚）、批量动作、未读/置顶双列表自愈 |
| `kb.ts` | 知识库：页码分页（整页替换语义）、六态轮询（单 tick 双条件 5s）、上传/URL 收藏/删除、飞书导入任务三函数 |
| `memory.ts` | 记忆：settings/items/profile 读取与分页、P1 写动作（添加/编辑/删除/清空/导出/画像/恢复/冲突/抽取任务），与 `api/memory.ts` 同名委托 |
| `artifact.ts` | 产物：`syncThread` 门控（has_artifacts=true 才拉）/ `load` / 失败静默 / done 刷新 / 切线程过期丢弃 |
| `prefs.ts` | 偏好：lang/model/incognito/onConflict/theme，localStorage `ai-search.*` 同步，经 guards 守卫读值 |

## 硬规则
1. 一律 setup store（`defineStore('name', () => {...})`）；动作经 `api/` 或 `sse/` 发请求，禁止裸 fetch / 散写 URL；turn.ts 编 SSE 经 `turnStream.subscribeTurn`，事件只经 `applyEvent` 单入口进状态机。
2. **运行中轮以流式增量呈现、终态以 REST 为准源**：`reconcile()` 对 running/awaiting 轮保留流式内容（后端 answer_md 仅终态落库，替换会清空流式内容）。
3. store 不持有 EventSource（传输层在 `sse/turnStream.ts`，其不 import store，依赖单向）。
4. 乐观更新 + 失败回滚 + toast（服务端 message）模式见 threadList/turn/prefs；400001 双语义按契约 message 钉值分支。
5. 错误归一用 `api/client.ts` 的 `normalizeError`；错误码常量取 `constants/errors.ts`。
6. localStorage：键统一 `ai-search.*`，读值先经 `utils/guards.ts` 守卫收窄，存储不可用 try/catch 静默降级。
7. 其余根级约定按根级 [../../../AGENTS.md](../../../AGENTS.md)。
