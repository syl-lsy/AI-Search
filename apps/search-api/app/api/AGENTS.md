# api — HTTP 路由层（只做路由、校验、依赖注入）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：把 HTTP 请求翻译成对 service 的调用——**路由层零业务逻辑**，校验（pydantic DTO / Query / 枚举白名单）与依赖注入在本层，归属校验、状态机判定、持久化全部在 `services/`。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `v1/` | 用户面 v1 路由（[v1/AGENTS.md](v1/AGENTS.md)）：threads / turns / kb / kb_images / memory / models / sources / artifacts / health |
| `internal/` | 沙箱专用中继面（[internal/AGENTS.md](internal/AGENTS.md)），`include_in_schema=False` |
| `webhooks.py` | Langfuse webhook 端点，挂 `/api/webhooks/langfuse/{alerts,experiments}`（非 v1 前缀） |

## 硬规则
1. **零业务逻辑**：只做解析、参数校验、依赖注入、调 service。业务语义（归属 404001、状态判定、错误码）都在 service 里下沉；发现路由里堆 if/else 业务逻辑即违规。
2. **依赖统一从 `app.dependencies` 取**：`get_db` / `get_current_user`（user_id 服务端隐式注入）/ `get_model_mapping` / `get_event_bus` / `get_asset_snapshot` 等；不直捣 `db/` / `config_center/` / `event_bus` 单例。可替换的依赖缝（如 `get_thread_service`、`get_artifact_service`）定义为模块级函数供 `dependency_overrides` 替换。
3. **DTO 统一出口**：`from app.schemas import ...` 取 DTO/枚举（`schemas/__init__.py` 是单一出口），不直接 import 子模块内部名（契约冻结，见 [api.md](../../../../docs/contract/api.md)）。
4. **`/api/` 前缀与信封**：成功响应由 `core/middleware/response.py` 包成 `{code, data, message}`；**流式/非 JSON 响应必须自设 `request.state.is_stream = True`**（SSE、FileResponse、二进制流），否则被当 JSON 包装命中 500001；`/health` 不挂 `/api/` 前缀故天然免包装。错误侧一律抛异常类，禁止手拼 `JSONResponse` 错误体。
5. **BackgroundTasks 与事务顺序**：`get_db` 请求级会话（事务边界见 db 卡），teardown commit 早于响应发送；入队类路由（kb 上传/memory job/turns 提交）在 `add_task` 前对落库行 `commit`，保证 worker 新 session 读得到已提交行（短事务例外）。
6. **序列化口径**：可选键缺则省略（不补 null）的契约用 `model_dump(mode="json", exclude_unset=True)` 出 JSON，不靠 `response_model`。
7. **webhooks 先验签后解析**：`webhooks.py` 先 `verify_webhook_signature`（常量时间、±300s 窗口）再读 JSON；两端点只按路径+各自密钥区分，零 payload 嗅探。

## 改动流程 / 命令
- 新增端点：先改契约 [api.md](../../../../docs/contract/api.md) → 本层路由/校验 → service → 测试（unit/integration/e2e）。
- 门禁：`make test-unit`、`make test-integration`、`make typecheck`（从仓库根）。
