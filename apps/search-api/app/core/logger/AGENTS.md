# logger — 日志体系唯一配置处（loguru + LogRecord 结构化记录）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../../AGENTS.md](../../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：loguru 的唯一配置点与结构化日志记录体系——业务代码只从这里 `from app.core.logger import ...`，不散落自建 logger/出口。

## 目录地图
| 文件 | 职责 |
|---|---|
| `log_record.py` | `LogRecord` 基类（字段即 extra）+ `setup_logging()`（dev 彩色控制台 + ERROR 文件；prod 单行 JSON stdout）+ `request_id_var`（contextvars）+ 脱敏工具 `sanitize_log_text` / `redact_secret_query` / `sanitized_cause` |
| `request_log.py` | `RequestLog`——每请求一条（成功走 logging 中间件、异常走全局处理器） |
| `business_log.py` | `BusinessLog` + `@service_logger` 装饰器（业务操作日志） |
| `db_log.py` | `DBLog`——SQL 执行与慢查询告警 |
| `agent_log.py` | `AgentLog`——图节点/Agent 运行日志 |
| `config_log.py` | `ConfigLog`——Nacos 换版/降级留痕 |
| `cron_log.py` | `CronLog`——周期任务日志 |

## 硬规则
1. **从这里 import**：`from app.core.logger import RequestLog` 等；禁止直接 `from loguru import logger` 在业务模块自建出口（配置只在 `log_record.setup_logging` 一处）。
2. **每请求恰好一条日志**：成功路径由 logging 中间件 `log.success()`；异常由全局异常处理器经 `request.state.request_log` 按级落（业务/协议 warning、未知 error 带栈）；`request_id_var` 贯穿全链路。
3. **结构化字段走子类**：新增日志类型 = 新增 `LogRecord` 子类并在此 `__init__.py` 导出；不要用裸 `logger.info` 拼字符串。
4. **日志面安全**：外部派生文本（LLM/沙箱可控）拼进日志前经 `sanitize_log_text`（剥控制符压单行+限长）；密钥/票据/URL query 秘密经 `redact_secret_query` / `sanitized_cause` 掩码——日志零 payload 零票据。
5. **`setup_logging()` 在 `main.py` 顶层调用**（其余组件打印日志之前）；uvicorn 标准库日志由 `main.py` 关闭，单一管线。

## 改动流程 / 命令
- 改格式串/字段集后跑 `make test-unit`（观测/日志护栏单测），并核对生产 JSON 形态。
