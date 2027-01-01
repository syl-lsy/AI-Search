# core — 横切基础设施（配置 / 日志 / 中间件 / OpenAPI / 观测）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：全服务共享的横切面——环境配置唯一读取处、日志体系唯一配置处、中间件注册表、OpenAPI 信封同步、Langfuse 观测回调。业务模块只消费，不自建同类出口。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `config.py` | `BaseSettingsWithEnv` + 按前缀分组 Settings（`DB_`/`MINIO_`/`NACOS_`/`LITELLM_`/`LANGFUSE_`/`SANDBOX_`/`SSE_`/`KB_`/`LOG_`/`FEISHU_`/`ES_`/`MCP` 凭据）与模块级单例 `*_settings`；密钥 `SecretStr`；出站 URL 校验 http/https |
| `logger/` | loguru 日志体系唯一配置处（[logger/AGENTS.md](logger/AGENTS.md)） |
| `middleware/` | 中间件注册表（[middleware/AGENTS.md](middleware/AGENTS.md)） |
| `openapi.py` | `setup_openapi(app)`：`/api/` 成功响应 schema 包成 `ApiResponse_*` 信封组件，与 `middleware/response.py` 契约双侧一致 |
| `observability.py` | 轮级可观测 callbacks（Langfuse trace root=turn_id、session=thread_id）+ `UsageCollector` token 累计；未配置/异常回落空表不阻塞主链 |
| `studio_observability.py` | `make studio` 下经 configure-hook 激活自托管 Langfuse 散点 trace（`STUDIO_LANGFUSE` 门控） |

## 硬规则
1. **配置唯一读取处**：业务代码禁止另建 `Settings` 实例或直接读 `os.environ`；一律从 `*_settings` 单例取值。配置三分法（`.env` 重启生效 / Nacos 热更 / 代码常量）以根级为准，本文件只是 `.env` 侧唯一落点。
2. **密钥与 URL 安全**：密钥字段一律 `SecretStr`（仅经 `get_secret_value()` 在连接/请求头处取值）；出站 URL 字段在配置层校验 scheme 为 http/https，出站目标只来自部署配置、严禁请求参数充当 URL。
3. **compose 消费型变量不声明**：`NACOS_AUTH_*`、`LITELLM_MASTER_KEY`/DB 四件、`MINIO_ROOT_*`、`SEARXNG_SECRET`、`ES_MEM_LIMIT` 等由容器消费，不进本组（单测反例兜住）。
4. **改响应信封必须双侧同动**：改 `{code, data, message}` 形状要同时改 `middleware/response.py` 与 `openapi.py`（契约冻结面）。
5. **日志出口单一**：任何日志经 `app.core.logger` 的 LogRecord 体系；观测 SDK 异常只告警不抛。

## 改动流程 / 命令
- 改 `config.py`：同步 `.env.example` 与 [ARCHITECTURE](../../../../docs/ARCHITECTURE.md) §7 变量清单；跑 `make test-unit`（`test_config.py` 有例外清单断言）。
