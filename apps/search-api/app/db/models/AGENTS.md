# models — ORM 表模型（逐表一文件，进 Base.metadata）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../../AGENTS.md](../../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：按 [data-model.md](../../../../../docs/contract/data-model.md) DDL 契约逐表落地的 SQLAlchemy ORM 模型；`__init__.py` 统一 import 确保进 `Base.metadata`。

## 目录地图
| 文件 | 表的域 |
|---|---|
| `thread.py` / `turn.py` / `turn_event.py` | 线程 / 轮 / 轮事件（`uq(thread_id, seq)`） |
| `turn_feedback.py` / `turn_image.py` / `approval.py` | 轮反馈 / 附图登记 / HITL 审批（`TurnApproval`） |
| `source.py` / `snapshot.py` / `artifact.py` | 来源 / 快照 / 产物 |
| `kb.py` / `kb_image.py` | KB 文档+分块+导入任务 / KB 图片 |
| `intake.py` / `preference.py` | travel intake 挂起行（`TurnIntake`，0027）/ 用户偏好键值（`UserPreference`，0028） |
| `memory.py` | 记忆辅助四表（`UserMemorySettings`/`MemoryEvent`/`MemoryArchive`/`MemoryExtractionJob`）；store 记忆条目不建 ORM |
| `eval.py` / `decision_divergence.py` | 评测镜像表（`EvalRun`/`EvalItem`）/ 决策分歧样本 |
| `user.py` | 默认用户 |

## 硬规则
1. **契约优先**：字段/类型/约束对齐 data-model.md；枚举列 varchar 无 CHECK（枚举只在 DTO 层）。
2. **新增模型须同步 `__init__.py`**（import + `__all__`），并同批交付迁移。
3. **ORM ≠ DTO**：不 import `app/schemas/`；模型不承担业务方法。
4. 全部在 public schema；langgraph schema 表不在此建（库自管）。
