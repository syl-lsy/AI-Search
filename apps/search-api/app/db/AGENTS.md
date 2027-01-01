# db — 数据访问层（SQLAlchemy 引擎/会话 + langgraph 域 + ORM 模型）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：数据库连接、会话与事务边界、LANGraph checkpointer/store 装配、全部 ORM 表模型；api 层不得直捣本层（经 `dependencies.get_db` 等出口）。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `base.py` | `Base(DeclarativeBase)`——Alembic `target_metadata = Base.metadata` |
| `session.py` | `get_engine()` 懒加载引擎单例（URL.create 拼装、`SecretStr` 取值）、`get_session_factory()`、`get_db()` 请求级会话与**事务边界**、SQL 慢查询事件钩子、`render_main_option_url()` |
| `langgraph_store.py` | langgraph schema 域装配（ADR-M1）：psycopg 双值 `search_path`；`AsyncPostgresStore`（长期记忆 store + pgvector 语义检索）与 `AsyncPostgresSaver`（checkpointer）双单例运行时 |
| `seed.py` | 默认用户 seed（由迁移 0001 幂等调用；全 ORM 单元工作、零裸 SQL） |
| `models/` | 逐表 ORM 模型（[models/AGENTS.md](models/AGENTS.md)） |

## 硬规则
1. **引擎/会话单一入口**：业务代码不得另建 engine/sessionmaker；`get_engine()` 懒加载单例，连接池参数读 `DB_` 组（`DB_POOL_SIZE`/`DB_MAX_OVERFLOW`）。
2. **事务边界在 `get_db`**：service 只 `flush()`；`get_db` 负责请求级 commit/rollback；`TurnRunner` 自持 session factory 走短事务（每次持久化开短事务即 commit 即归还）。
3. **连接串组装纪律**：`URL.create` 转义特殊字符，密码经 `get_secret_value()` 唯一出口（f-string 裸拼 SecretStr 会拼进打码掩码）；本层不硬编码连接串/密钥，统一读 `db_settings`。
4. **langgraph schema 自管**：`checkpoints`/`store`/`store_vectors` 等表由库 `setup()` 幂等创建与升级（启动钩子 `setup_checkpointer()`），项目代码不做其直接 SQL、Alembic 不纳管（`migrations/env.py` include_name 只留 public）。pep 装配四参数（autocommit/prepare_threshold/row_factory/双值 search_path）逐字必守。
5. **新表模型必须被 `models/__init__.py` import**，否则不进 `Base.metadata`、autogenerate 恒出空迁移；ORM 变更与迁移同批交付。
6. **慢查询钩子**：超过 `LOG_SLOW_QUERY_THRESHOLD`（默认 200ms）经 `DBLog.warning` 留痕；钩子保持模块级函数以便单测直调。

## 改动流程 / 命令
- 迁移入口：`make db-migrate`（生成）/ `make db-upgrade` / `make db-downgrade` / `make db-current`（均从仓库根）。
- 改 `session.py` 连接池或 URL 组装时，`migrations/env.py` 的 `_database_url` 须同口径改。
