# app — search-api 应用层总纲（装配 + 子域索引）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)｜冲突优先级：根级铁律 > 本卡 > 上级一般约定

职责：装配入口与子域根；管装配顺序、依赖出口、跨域边界。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `main.py` | 启动装配：顶层关 uvicorn 日志+`setup_logging()`；`lifespan` 序启资产中心→EventBus→工具注册表→ThreadScheduler→checkpointer→crons→RAG/导入 worker（逆序收口）；注册中间件/异常/OpenAPI/路由 |
| `dependencies.py` | **api 唯一 DI 出口**：get_db/get_asset_center/get_asset_snapshot/get_event_bus/get_model_mapping/get_current_user/get_store/get_checkpointer |
| `api/` | 路由层 · [卡](api/AGENTS.md) |
| `schemas/` | Pydantic DTO 层 · [卡](schemas/AGENTS.md) |
| `services/` | 业务逻辑层 · [卡](services/AGENTS.md) |
| `db/` | 数据访问层 · [卡](db/AGENTS.md) |
| `core/` | 配置/日志/中间件/OpenAPI/观测横切 · [卡](core/AGENTS.md) |
| `config_center/` | Nacos 资产中心与降级/热更 · [卡](config_center/AGENTS.md) |
| `exception/` | 领域异常与全局处理器 · [卡](exception/AGENTS.md) |
| `agent/` | LangGraph 图/节点/工具/提示词/安全（[ARCHITECTURE](../../../docs/ARCHITECTURE.md) §4） |
| `benchmarks/` | M4 评测：数据集/判分/污染探针/experiment_runner（CLI benchmarks/cli.py） |
| `rag/` | KB 语料管线：normalizers/chunker/indexers/retrieval/飞书导入/图片中继 |
| `crons/` | 周期任务 CRON_TASKS：trace_cleanup/memory_ttl_sweeper/approval_timeout_sweep/feishu_sync/kb_image_ticket_sweep |
| `utils/` | 跨域小工具：history_recall/reasoning_chat_model/webhook_signature |

## 硬规则
1. **装配顺序=生命周期契约**：`main.py` lifespan 启停序与 `dependencies.py` 持有者 fail-fast 一致；新增进程级持有者须在 lifespan 启动、`dependencies.py` 暴露出口，未启动即取 `RuntimeError`，业务不自建实例。
2. **依赖只从 `dependencies.py` 拿**：api 层（含路由依赖缝）不直捣 `db/`、`config_center/`、`services/event_bus.py` 单例；测试替换走 `dependency_overrides`。
3. **路由注册**：`health_router`（无前缀、不走信封）+ `api/v1/*`、`api/internal/*`、`webhooks`；新路由须 `main.py` 显式 `include_router` 并同步 [api.md](../../../docs/contract/api.md)。
4. **启动钩子不阻塞**：孤儿轮清理、KB/导入重入队等恢复动作 best-effort 记日志、失败不抛，就绪探针如实反映。
5. **横切能力走 `core/`**：配置/日志/中间件注册表/OpenAPI 信封同步的唯一出口——业务不自建出口。
6. **图外功能不进节点五步闭环**：followups、首页推荐池等按普通 TDD 交付，实验功能默认关闭/失败静默。

## 命令
- `make dev`/`make test-unit`/`make test`/`make typecheck`；改 `main.py` 后至少跑 `make test-unit`+`make typecheck` 并核对生命周期顺序注记。
