# services — 业务逻辑层（DTO 进 DTO 出，只 flush 不 commit）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：全部业务逻辑落点——api 层只调本层；service 继承 `BaseService`（注入会话），ORM 不逃出本层。

## 目录地图
| 文件 | 职责 |
|---|---|
| `base.py` | `BaseService`（持 `self.db`）+ `PageResult[T]` 泛型分页结果 |
| `turn_service.py` | 核心：`ThreadScheduler` 四策略（reject/enqueue/interrupt/rollback）+ `TurnRunner` 消费图事件流→SSE+落库、终态不变式、取消/失败/超时收口（文件头即契约，改前必读） |
| `thread_service.py` | 线程 CRUD 与聚合读、建轮事务内并发裁决配合 |
| `event_bus.py` | 轮次事件总线（ADR-003）：线程级单调 `seq`、缓冲+多订阅者扇出、重放/续传源（SSE 只读这里） |
| `artifact_service.py` | 产物列表/下载与来源快照读取（归属 404001/404002） |
| `kb_image_service.py` | KB 图片读取、票据中继、白名单/大小限制 |
| `memory_service.py` / `memory_extraction_service.py` | 记忆管理（`InventoryPack`）/ 抽取管线（jobs） |
| `turn_image_service.py` / `vision_service.py` | 附图登记 / 图外前置转写 |
| `turn_feedback_service.py` / `followups_service.py` | 轮反馈 / 追问生成 |
| `preference_service.py` | 偏好键值（`travel.intake.ask_continue`；缺省 false/upsert） |
| `decision_divergence.py` / `eval_capture.py` / `turn_diagnostics.py` | 分歧样本 / 评测采集 / 诊断投影 |
| `webhook_runs.py` / `object_cleanup.py` | webhook 幂等/冲突裁决 / 对象清理 |

## 硬规则
1. **DTO 进 DTO 出**：入参/返回都是 `app/schemas/` DTO；ORM 不出本层。
2. **只 `flush()` 不 `commit()`**：事务边界在 `get_db`；仅 `TurnRunner`/KB worker/入队前提交等短事务例外可 `commit()+close()`，须 docstring 标注理由。
3. **非库耗时工作前先 `commit()` + `close()`** 释放连接（短事务模式）；不持连接调外部 SDK/对象存储。
4. **`TurnRunner` 终态不变式**：先落 `turns` 行（status/answer/usage/timing/finished_at）再 publish `done`；打断/取消非故障——不产生 `error` 事件；`error` 后必跟 `done`。
5. **`ThreadScheduler` 决策矩阵**（api.md §0 / ADR-010）：`reject` 有未终态轮即 409001；`enqueue` 深度上限 1；`interrupt`/`rollback` 打断 running；缺省取快照 `turn.default_on_conflict`（热更仅对新提交）。
6. **`EventBus` 单进程内存**：重启须 `seed_thread_seq`，否则新轮 seq 撞 `uq(thread_id, seq)`；token/thinking/context_compact 只发布不落 `turn_events`（ADR-003 第 4 条）。
7. **业务拒绝抛 `BusinessException` 子类**，不返回错误字典。

## 改动流程 / 命令
- 改 `turn_service.py` / `event_bus.py` 高风险：先读文件头 → 补红绿 → `make test-unit`+`make test-integration`+`make typecheck`。
