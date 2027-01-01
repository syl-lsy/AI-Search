# schemas — Pydantic DTO 层（请求/响应契约）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：API 边界的请求/响应 DTO 与共享枚举——**与 `db/models/`（ORM）严格分离，互不混用**；api 层与 service 层交换数据一律走这里的模型。

## 目录地图
| 文件 | 职责 |
|---|---|
| `__init__.py` | 统一重导出：`from app.schemas import ...` 的单一出口（含 `__all__`） |
| `common.py` | 分页基座 `PageRequest`（limit 默认 50 上限 200）/ `PageResponse[T]` + 枚举 `SearchMode`、`OnConflict`、`TurnStatus` |
| `thread.py` | 线程域：`ThreadCreate` / `ThreadBrief` / `ThreadDetail` / `ThreadListQuery` / `ThreadPatchRequest` / `TurnSkeleton` 等 |
| `turn.py` | 轮次域：`TurnCreate` / `TurnDetail` / `TurnError` / `UsageBrief` / `SourceBrief` / `StageBrief` / `AttachedImage` / `ApprovalDecision*` / `MemoryHits` 等 |
| `artifact.py` | `SnapshotDetail` / `TurnExportResult` |
| `feedback.py` | `FeedbackRequest` / `FeedbackResponse` |
| `kb.py` | KB 文档/分块/导入任务 DTO |
| `memory.py` | 记忆 settings/items/jobs DTO |
| `model.py` | `ModelListResponse` / `ModelOption` |
| `preferences.py` | preferences 域 DTO：`AskContinueRead` / `AskContinueUpsert`（REST 键 `ask_continue_enabled`，StrictBool） |
| `trip.py` | travel TripPlan 模型族（钉定书 §二：TripPlan/五域卡/逐日/预算/溯源对 + 四专家 response_format 域捆绑卡 Transport/Hotel/Attraction/DiningExpertOutput）——camelCase 别名双形态，`to_artifact()` 为 artifact JSON 契约面；agent 节点受控依赖边（schemas 为叶 DTO 层，单向无环） |

## 硬规则
1. **DTO ≠ ORM**：service 返回 DTO，不把 ORM 对象带到 api 层（如需转换用 `XxxResponse.model_validate(orm_obj)`）；本目录不 import `app.db.models` 或 `app.db`。
2. **枚举是 API 边界冻结值**：`SearchMode = Literal["fast","deep","travel"]`、`OnConflict = Literal["reject","enqueue","interrupt","rollback"]`、`TurnStatus` 七值（含 `awaiting_approval`）；改枚举值 = 改契约，须先改 [api.md](../../../../docs/contract/api.md) 与 [data-model.md](../../../../docs/contract/data-model.md)。ORM 列保持 varchar 无 CHECK。
3. **新增 DTO 必须从 `__init__.py` 重导出**并加入 `__all__`；api 层只 `from app.schemas import ...`。
4. **契约对齐**：字段名/可选性/默认值以 `docs/contract/api.md` 为准；「可选键缺则省略」语义由路由序列化口径（`exclude_unset=True`）落实，DTO 字段默认 `None`。
5. 前端镜像 `frontend/src/types/api.d.ts` 与本目录字段互为静态镜像——本目录变更须同批同步镜像（见 [frontend-api.md](../../../../docs/contract/frontend-api.md)）。
