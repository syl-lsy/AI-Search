# components/search — 提问输入与模型选择

> 上级：[../AGENTS.md](../AGENTS.md)｜域总纲：[../../../AGENTS.md](../../../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `SearchCard.vue` | 提问输入卡（三处复用：首页大卡/历史页内嵌/答案页追问框）；Enter 提交、Shift+Enter 换行（IME 组合 Enter 不劫持）；streaming=true 提交钮变停止；附图双入口（选择/粘贴）；suggestions 插槽 |
| `HomeSuggestions.vue` | 首页输入推荐面板（query<2 热门池前 6；≥2 250ms 防抖匹配历史前 5；listbox/option a11y） |
| `ModelSelect.vue` | 模型切换 chip（自调 GET /models + prefs.model；无选择展示 default；button+listbox） |

## 硬规则
1. `SearchCard` 的附图状态由父页面持有（`v-model:images`）；双硬帽与 MIME 白名单常量在 `constants/imageAttach.ts`：每轮 ≤3 张、单张原始 ≤5MB、`image/png|jpeg|webp|gif`。
2. 提交/追问/停止/推荐的编排归 views 与 turnStore；组件只 emit（HomeSuggestions 选中复用 HomeView `submit()`）。
3. 阈值与开关不在此散写：有 Nacos 键的归 Nacos，纯前端阈值归 `constants/ui.ts`（配置三分法）。
