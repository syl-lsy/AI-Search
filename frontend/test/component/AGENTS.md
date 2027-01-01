# frontend/test/component — 组件渲染与交互测试

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
`*.test.ts`（52 个）：组件级用例，覆盖 `Timeline`/`AnswerRenderer`/`AnswerActions`/`TurnBlock`/`ApprovalSheet`/`HitlSheet`/`Memory*`/`KbChunkDrilldown`/`LibraryView`/`SourcePanel`/`HomeSuggestions` 等。

## 硬规则
1. `@vue/test-utils` mount 真实组件；i18n 用真身（`@/i18n`）；类型走 `api.d.ts`。
2. 不真网络：mock store/API 层，聚焦 props/emit/条件渲染/无障碍/禁用态投影。
3. 纯展示安全口径以 `docs/contract/frontend-api.md` 为准（如禁 `v-html`、裸值展示约定）。
4. 覆盖面变化时同步 vitest 80% 门禁（根级门禁）。

## 改动流程 / 命令
```bash
make test-frontend-component
# 等价：pnpm --filter frontend exec vitest run test/component
```
