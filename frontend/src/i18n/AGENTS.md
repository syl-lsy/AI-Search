# i18n — vue-i18n 词表与实例

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 契约：[frontend-api.md §7](../../../docs/contract/frontend-api.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `index.ts` | `SUPPORTED_LOCALES=['zh-CN','en-US']`、`DEFAULT_LOCALE='zh-CN'`；`zhCN` 词表（`enUS: typeof zhCN` 同构）；`createAppI18n()` / 单例 `i18n` / `setLocale()` / `AppMessages` 类型 |

## 硬规则
1. 仅 `zh-CN | en-US`，缺省 `zh-CN`；四页界面文案全部走 `$t()`，切语言即时生效（响应式不刷新）。
2. 持久化 `localStorage['ai-search.lang']` 由 `stores/prefs.ts` 负责；本模块只管实例与切换。
3. 回答语言与界面语言解耦：locale 不影响任何请求参数（OQ-5）。
4. 错误文案直接展示服务端 `message`（已是中文），一期不做错误码→文案映射。
5. 新增词条两语言同批补齐（`enUS` 与 `zhCN` 同构，缺键由 vue-tsc 报错）。
