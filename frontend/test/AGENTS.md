# frontend/test — 前端四层测试

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `unit/` | 纯逻辑单测（32 个 `.test.ts`：store/api/markdown/theme/stream 状态机等） |
| `component/` | 组件渲染与交互（52 个：Timeline/AnswerRenderer/ApprovalSheet/Memory* 等） |
| `integration/` | 跨模块联装（14 个：sse-pipeline/direct-turn/kb-api/memory-api/router 等） |
| `e2e/` | Playwright GUI 黑盒（10 个 `.spec.ts`），打真服务 |
| `helpers/mockEventSource.ts` | 原生 EventSource 测试替身（对齐 WHATWG 具名事件派发语义） |

共享夹具在 `src/mocks/`（envelope/SSE 序列/threads/turnDetails 等信封形态）。

## 硬规则
1. **四层分工**：unit=不挂组件的纯逻辑；component=`@vue/test-utils` mount 渲染交互；integration=真 store(+真 turnStream) 联装、mock REST/EventSource；e2e=真浏览器打真服务（webServer 自动 `pnpm dev` :5173）。
2. **红绿循环**（根级 TDD 纪律）：unit 先行 → 最小实现 → component/integration 补齐。
3. `vitest.config.ts` 收集 unit/integration/component；coverage include `src/**` 四维阈值 80%（e2e 不计，属根级门禁）；`main.ts`/css/d.ts 已声明排除理由。
4. Playwright：`workers=1`（真 LLM 轮并发互撞）、`retries=0`、`timeout=120s`（长用例 spec 内 `setTimeout` 放大）；探针不在回归套件内。
5. mock 用 `src/mocks/` 信封形态；EventSource 一律经 `helpers/mockEventSource.ts` 注入，勿用真实浏览器全局。

## 改动流程 / 命令
```bash
make test                   # 全栈门禁（后端+前端三层）
make test-frontend          # 前端三层 + 覆盖率门禁
make test-frontend-unit
make test-frontend-component
make test-frontend-integration
pnpm --filter frontend exec playwright test   # GUI e2e（真服务）
```
