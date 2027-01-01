# frontend/test/integration — 跨模块联装测试

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
`*.test.ts`（14 个）：`sse-pipeline`（真 turnStream+store，mock REST/EventSource）、`direct-turn`/`fallback-turn`/`answer-reselect`、`kb-api`/`kb-polling`/`kb-image-turn`、`memory-api`、`artifact-store`/`artifact-view`、`router`、`scroll-follow`、`client-wiring`、`envelope-roundtrip`。

## 硬规则
1. 联装真 store 与真传输层；REST（`@/api/client`）mock，EventSource 用 `helpers/mockEventSource.ts`。
2. 覆盖 §7.4 事件序列回放、断线重连补帧与去重、done↔REST 对账、信封往返。
3. 与 component 分工：本层压跨模块装配与状态机，不重复做单组件渲染断言。
4. 先红后绿（根级 TDD 纪律）。

## 改动流程 / 命令
```bash
make test-frontend-integration
# 等价：pnpm --filter frontend exec vitest run test/integration
```
