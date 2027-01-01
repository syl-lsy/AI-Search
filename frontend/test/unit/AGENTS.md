# frontend/test/unit — 纯逻辑单测

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
`*.test.ts`（32 个）：`client`/`api-modules`/`turn-store`/`turn-stream`/`turn-reselect`/`memory-store`/`markdown-render`/`theme`/`scroll-controller`/`render-throttle`/`compress-image`/`export-thread` 等，按被测模块命名。

## 硬规则
1. 只测纯函数/store/模块导出逻辑，不 mount 组件（归 component）、不依赖 DOM 布局。
2. 别名 `@` → `src`；jsdom 环境；不真网络（mock axios/EventSource 替身）。
3. 先红后绿（根级 TDD 纪律）；断言行为不断言实现细节。
4. mock 数据用 `src/mocks/` 信封形态，与后端契约对齐。

## 改动流程 / 命令
```bash
make test-frontend-unit
# 等价：pnpm --filter frontend exec vitest run test/unit
```
