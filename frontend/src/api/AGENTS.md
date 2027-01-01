# api — REST 请求唯一出口

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 契约：[../../../docs/contract/api.md](../../../docs/contract/api.md)、[../../../docs/contract/memory-api.md](../../../docs/contract/memory-api.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `client.ts` | axios 实例 + 信封解包 + 错误归一（唯一网络底层；`apiGet/apiPost/apiPut/apiPatch/apiDelete/apiDownload`、`ApiError`、`normalizeError`、`isEnvelope`、`unwrapEnvelope`） |
| `threads.ts` | 线程域：列表 / 详情 / PATCH / DELETE（api.md §2.2/§2.3/§2.10/§2.11） |
| `turns.ts` | 轮次域：feedback（§2.9）/ regenerate（§2.12）/ export（§2.8）/ approval（§2.13） |
| `kb.ts` | 知识库域：文档列表 / 上传 / URL 收藏 / 删除 / 导入任务 / 溯源下钻 / KB 图片 URL 构造（§4.1~§4.10；`/api/v1/kb/images/` 字面量唯一落点） |
| `memory.ts` | 记忆域：P0 五函数 + P1 九函数 + 抽取任务三函数（memory-api §4） |
| `artifacts.ts` | 产物列表（api.md §5.2） |
| `sources.ts` | 来源快照（§5.1） |
| `suggestions.ts` | 首页推荐池（§3.2） |
| `models.ts` | 模型切换器数据（§3.1） |

## 硬规则
1. **唯一出口**：所有 REST 请求经 `client.ts` 的 `api*` 函数；组件与 store 禁止裸 fetch、禁止散写 URL 或 `/api/v1/...` 字面量（KB 图片路径字面量唯一落点 = `kb.ts` 的 `kbImageUrl`）。
2. **baseURL 与超时**：`API_BASE_URL = import.meta.env.VITE_API_BASE_URL || ''`（空=同源相对路径，走 vite dev proxy）；`AXIOS_TIMEOUT_MS = 30_000`；SSE 不走本层（走 `sse/turnStream.ts`）。
3. **信封约定**：拦截器统一解 `{"code","message","data"}`，`code !== "0"` 抛 `ApiError(code, message)`（`message` 直达 toast，中文文案服务端已备好）；信封畸形抛 `ApiError('500001', NETWORK_FALLBACK_MESSAGE)`。`normalizeError(err)` 归一任意异常（已归一的 `ApiError` 直通，不二次降级）。
4. **下载类端点不走信封**：`apiDownload(url)` 以 `responseType:'blob'` 返回 Blob（记忆导出 §4.9 消费）；产物下载走 `download_path` 原样锚点跳转，不进本层。
5. **URL 一律契约完整路径**（`/api/v1/...`），逐字对齐契约文档；类型全部取自 `types/api.d.ts` 镜像。信封解包单点 `as T` 属允许的收窄边界（信封已守卫），端点级形态防线 = 镜像类型 + fixture 测试 + 评审 diff。
6. 新增/改动端点：先核对契约文档章节 → 同批更新 `types/api.d.ts` → 在本目录建函数 → store 动作同名委托（如 `memory.ts` 九函数与 `memoryStore` 一一同名）；错误分支用 `constants/errors.ts` 具名常量，不散写魔法字符串。
