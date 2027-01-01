# migrations — Alembic 迁移版本目录

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：search-api 服务自管的数据库迁移链（`alembic.ini` 指向本目录），当前 `versions/` 下 25 个版本文件（0001 → 0025）。

## 目录地图
| 文件 | 职责 |
|---|---|
| `env.py` | 异步迁移环境：连接串由 `db_settings` 组装（不落盘）、`target_metadata = Base.metadata`、`include_name` 只纳管 public（langgraph 表不归 Alembic） |
| `versions/` | 版本文件（`<rev>_<slug>.py`）；0001 含默认用户 seed |
| `script.py.mako` | 新版本文件模板 |

## 硬规则
1. **只走 Makefile**：`make db-migrate`（autogenerate）/ `make db-upgrade` / `make db-downgrade` / `make db-current`（从仓库根跑；迁移在 `apps/search-api` 包上下文执行）。
2. **迁移链线性不可改**：不改已入库历史版本，修正一律新增版本；`down_revision` 串联。
3. **autogenerate 后必须人工审查 diff**：删改列/索引、类型变更须对照 [data-model.md](../../../docs/contract/data-model.md) 逐条核对，不允许盲信自动生成。
4. **ORM 变更与迁移同批交付**；new 表模型须在 `app/db/models/__init__.py` import 后才进 metadata。
5. 迁移内不硬编码连接串/密钥，连接一律由 `env.py` 从 `db_settings` 组装。
