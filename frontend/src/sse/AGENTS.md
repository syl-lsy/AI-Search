# sse — SSE 传输层唯一出口

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 契约：[frontend-api.md §3](../../../docs/contract/frontend-api.md)、[api.md §7](../../../docs/contract/api.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `turnStream.ts` | 连接/重连/心跳看门狗/合帧节奏/断线续传/连接注册表/保活窗口全部收敛于此；**文件头 L1~L15 生命周期清单是改动前必读规范** |

## 硬规则
1. **不 import 任何 store**（依赖单向）：事件经回调交 `turnStore.applyEvent` 单入口；`subscribeTurn` 注册表保证同一 `turnId` 至多一条活跃连接（先关旧再建新）；外部关闭由 store `closeStream()` 驱动。
2. 重连：原生 EventSource 自动重连先行（不自造 Last-Event-ID header），连续/致命失败才前端接管，指数退避 1s/2s/4s 封顶 15s。
3. 心跳看门狗：服务端 15s `: ping` 注释行原生不可观测，以「首个业务事件武装后 3×心跳（45s）静默」近似；武装前静默不判超时（L9 排队轮）；`awaiting_approval` 等待期（L15）到达即解除武装，`approval_resolved`/业务事件恢复武装。
4. `done` 先同步冲刷 token/thinking 双缓冲再交付；fast 轮 `holdAfterDone` 保活窗口由 store 按 mode 传入（窗口权威在服务端，前端零常量零计时）；`error` 非终态，403002 拒答轮置等待关闭、不重连。
5. 断线续传：重放经 `seq` 门幂等去重；`fromSeq` 基线由 store 传入（`sessionStorage['ai-search.seq.{turnId}']`）；早于 `compactSeq` 放弃增量。
6. 流式渲染遵守 streaming-buffer 规范（合帧/flush、64KB 溢出全量 flush、每帧 floor 2 字符 + 追赶系数 k；参数常量集中文件头）。
7. 协议/事件名/生命周期变更必须同步 `docs/contract/frontend-api.md` §3 与 `types/api.d.ts`，并补 `test/unit/turn-stream.test.ts`（`mockEventSource` 复刻浏览器具名事件派发语义）。
