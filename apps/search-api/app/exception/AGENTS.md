# exception — 领域异常与全局处理出口

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：业务拒绝统一抛 `BusinessException` 子类，由全局处理器出口成 `{"code", "message"}` 响应——业务代码**禁止手拼错误 JSONResponse**。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `base.py` | `BusinessException(message, *, detail, original_exception)`——`message` 面向用户进响应体；`detail`/`original_exception` 只进日志 |
| 按域分文件 | `bad_request.py` / `not_found.py` / `conflict.py` / `config_center.py` / `database.py` / `kb.py` / `memory.py` / `attachment.py` / `export.py` / `feedback.py` / `snapshot.py` / `webhook.py` |
| `__init__.py` | 统一导出 `from app.exception import XxxException` + `__all__` |
| `handler/errors.py` | `ERROR_MAP`（异常类型 → 业务错误码, HTTP 状态, 默认消息）+ `PROTOCOL_ERROR_MAP`——**错误码唯一事实源** |
| `handler/handlers.py` | `exception_handler`：注册于 RequestValidationError / HTTPException / BusinessException / Exception 四处；MRO 查表，未知异常兜底 500001 不泄漏内部细节 |
| `handler/docs.py` | `generate_error_docs()`：错误码表自动注入 `/docs`「错误码说明」 |

## 硬规则
1. **新增异常三步**：（1）本目录按域文件新增 `BusinessException` 子类；（2）加进 `__init__.py` 的 `__all__`；（3）在 `handler/errors.py` 的 `ERROR_MAP` 注册（错误码、HTTP 状态、默认消息）——`/docs` 错误码说明自动更新。
2. **从包出口 import**：`from app.exception import XxxException`，不直捣子模块。
3. **错误码集中**：`ERROR_MAP` 是唯一事实源，按 MRO 回退最近已注册父类、最终兜底 500001；错误码含义与分配见 [api.md](../../../../docs/contract/api.md) §0。
4. **处理器是唯一出口**：它设 `request.state.exception_handled` 防信封二次包装；日志经 `request.state.request_log` 按级落（业务/协议 warning、未知带栈 error）——「每请求恰好一条日志」的异常侧。
5. **`message` 与 `detail` 边界**：`detail` 绝不进响应体（含 SQL/内部栈/密钥片段）。
6. **配置中心异常**：`ConfigCenterException` 为 503001（不可达且无缓存），由 `dependencies.get_model_mapping` 等自然冒泡，路由层零捕获。

## 改动流程 / 命令
- 新增错误码：先定契约（api.md §0）→ 本目录三步 → `make test-unit`（错误码/处理器测试）。
