# types — 契约静态镜像

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 契约：[frontend-api.md](../../../docs/contract/frontend-api.md) / [api.md](../../../docs/contract/api.md) / [memory-api.md](../../../docs/contract/memory-api.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `api.d.ts` | `api.md` / `memory-api.md` / `frontend-api.md` 字段与枚举的**冻结静态镜像**（本目录唯一文件）；文件头逐版登记镜像基准与已知欠账（改前先读头注） |

## 硬规则
1. **镜像纪律**：字段/枚举/事件/错误码变更必须与契约文档同批同步（`docs/contract/*` 升版 + 本文件同批改 + 镜像批 `vue-tsc --noEmit` 通过）；不得先改类型后改契约，也不得私自发散未登记形状。
2. **类型 ≠ 运行时正确**：`api.d.ts` 只是静态镜像、不是校验器。端点级形态防线 = 契约同步镜像 + fixture 测试（`test/unit/mocks.test.ts` 等）+ 评审 diff 核对。
3. **类型盲区纪律**（冻结契约 `frontend-api.md` §8 第 9 条）：
   - 禁 `as` 双重断言与 `@ts-ignore`；确需豁免写 `@ts-expect-error` + 行注释理由；
   - 无类型边界产物（localStorage / JSON.parse / 拦截器返回）先经 `utils/guards.ts` 守卫收窄再用；
   - `defineProps`/`defineEmits` 一律类型式声明；
   - 第三方库无类型时写本地 `.d.ts`。
4. 文件头的「镜像基准 / 欠账登记」行如实维护（契约升版未镜像须写明，不静默）；历史版本行只增不改写。
5. 允许的收窄边界：`api/client.ts` 单点解包后的 `as T`（信封已守卫验证），其余处不得新增裸断言。
