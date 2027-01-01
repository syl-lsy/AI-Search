# search-api — ai-search 后端服务 (FastAPI + LangGraph，导入包名 `app`)

> 上级/根级：[../../AGENTS.md](../../AGENTS.md)｜冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：类 Perplexity 检索引擎后端——fast/deep/travel 问答轮 (LangGraph 图)、KB、记忆、评测、Langfuse webhook 的 REST+SSE 面；安全/密钥、配置三分法、契约冻结、TDD、git 分工、文档巡检以根级为准，本卡只写服务内增量。

## 目录地图
| 路径 | 职责 |
|---|---|
| `pyproject.toml` | uv 依赖 (`==` 锁定) + `dev` 依赖组 |
| `langgraph.json` | Studio 四图入口 `main/fast/deep/travel` → `app.agent.graphs.<x>:graph` |
| `alembic.ini` + `migrations/` | 服务自管迁移 (`%(here)s/migrations`；连接串 `db_settings` 组装) |
| `app/` | 应用代码 (见 [app/AGENTS.md](app/AGENTS.md)) |
| `test/{unit,integration,e2e,fixtures}` | 三层测试 + 夹具 (见硬规则 5) |
| `resources/` | 评测静态资源 |
| `scripts/` (仓库根) | 运维/热更/探针脚本，不被 `app` 导入 |

## 硬规则
1. **分层铁律**：`api/` 只做路由+校验+DI；业务在 `services/`；**API 不直接调 LangGraph**；`schemas/` (DTO) ≠ `db/models/` (ORM)；service 只 `flush()` 不 `commit()` (事务边界在 `get_db`，TurnRunner/KB worker 短事务例外)；节点纯函数，持久化由 TurnRunner 消费事件流完成。
2. **依赖方向**：`api/ → services/ → agent/ → config_center/`；`agent` 永不 import `api`；`core/` 横切；`dependencies.py` 是 api 层唯一 DI 出口。
3. **版本锁定例外** (锁版本+单测护栏，升级前必跑，上游私有面)：`deepagents==0.7.32`、`langgraph==1.2.19`、`langchain-openai==1.7.4` (`ReasoningChatModel` 覆写私有 API)、`langfuse==4.18.0` (根级已列) + 本服务增量 `nacos-sdk-python==3.2.0`、`mcp==1.30.0`、`elasticsearch[async]==8.4.1` (server/jieba 三联动)；详见 `pyproject.toml`。
4. **迁移自管**：走 `alembic.ini` + `migrations/` (见 [migrations/AGENTS.md](migrations/AGENTS.md))；ORM 变更与迁移同批交付。
5. **测试三层 + marker 门控**：unit 全 mock 零网络 / integration 真依赖 (`.env.test`，缺凭证 skip) / e2e 真服务真库契约；`requires_db`/`requires_nacos`/`requires_langfuse`/`requires_llm`/`requires_search`/`requires_es` 注册于 `pyproject.toml`；结构化断言归测试，回答质量归评测线。
6. **契约文档**是冻结事实源 ([docs/contract/](../../docs/contract/api.md))：`api.md` (REST/SSE)、`data-model.md` (DDL)、`nacos-config.md` (Nacos 键位)、`frontend-api.md` (前端映射)。

## 命令 (仓库根执行；`.env` 按 cwd 解析，禁换目录裸跑)
- `make dev` (:8300) / `dev-frontend` / `studio` (:2024)
- `make test` / `test-unit` / `test-integration` / `test-e2e` / `test-frontend*`
- `make typecheck` (vue-tsc + 后端 pyright/ruff) / `db-migrate|db-upgrade|db-downgrade|db-current`
- `make infra-up|infra-down|preflight|smoke-infra|nacos-init` / `kb-es-backfill` / `eval-*`
