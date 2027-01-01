# mocks — 开发期/测试 fixture

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `envelope.ts` | `asEnvelope(data)` 包装成功信封 `{code:'0',message:'ok',data}`，供 client 守卫与集成联装测试 |
| `models.ts` / `suggestions.ts` / `threads.ts` / `turnDetails.ts` | 各域静态 fixture（api.md §2/§3/§7.2 镜像形态；覆盖 fast/deep/queued/direct/兜底/拒答/文件生成等终态） |
| `sseSequences.ts` | §7.4 典型事件序列 fixture（`SseWireEvent` 形态；不含 `: ping` 注释行） |

## 硬规则
1. fixture 一律为「信封内 data」形态（api.md §0），不包信封；需要完整响应时用 `asEnvelope`。
2. 仅开发期与测试使用；**e2e 必须打真服务（:8300）**，不得 mock 后端。
3. fixture 形状变更同步契约版本注与 `test/unit/mocks.test.ts`；不硬编码语义断言（文案以 Nacos 为准）。
