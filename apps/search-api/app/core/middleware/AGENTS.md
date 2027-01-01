# middleware — 中间件注册表（一文件一 MIDDLEWARE 元组）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../../AGENTS.md](../../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：进程内所有 HTTP 中间件的声明与注册（`register_middleware(app)` 是唯一挂载入口，`main.py` 只调它）。

## 目录地图
| 文件 | 职责 | 形态 |
|---|---|---|
| `cors.py` | CORS（读 `common_settings.cors_origins` 白名单，`allow_credentials=True`） | 类式，kwargs 生效 |
| `response.py` | `/api/` 成功响应统一信封 `{code, data, message}`（跳过异常态/流式/HEAD/1xx/204/304） | 函数式 |
| `logging.py` | 请求日志：生成 `request_id`、挂 `request.state.request_log`、每请求一条；`/internal/kb-image/` 路径脱敏 | 函数式 |
| `process_time.py` | 响应加 `X-Process-Time` 头（ms） | 函数式 |
| `__init__.py` | `MIDDLEWARES` 列表（注册顺序）+ `register_middleware` 挂载 | — |

## 硬规则
1. **注册顺序即生效顺序**：starlette 新注册插到头部，因此 `MIDDLEWARES` 里**越靠后越靠外**——当前顺序 `[process_time, logging, response, cors]`，即 cors 最外 → response → logging → process_time 最内。新中间件的位置须显式论证。
2. **一文件一 `MIDDLEWARE: tuple[Any, dict[str, Any]]`**：函数式中间件（`async def mw(request, call_next)`）的 kwargs 不生效（配置写闭包或读模块级 settings），给函数式塞非空 kwargs 会 `TypeError`；类式走 `add_middleware(Cls, **kwargs)`。
3. **新增中间件 = 新建文件 + 加入 `MIDDLEWARES` 列表**，不散落 `main.py`。
4. **信封与流式逃逸**：流式/非 JSON 端点必须自设 `request.state.is_stream = True` 跳过 `response.py` 包装；异常响应经 `request.state.exception_handled` 防二次包装。
5. **信封格式改动双侧同动**：本目录 `response.py` 与 `app/core/openapi.py` 一起改（契约冻结）。
6. `logging.py` 对路径做脱敏的敏感前缀（如票据）须随新端点同步扩展。

## 改动流程 / 命令
- 改动后跑 `make test-unit`（中间件/信封测试）+ `make typecheck`。
