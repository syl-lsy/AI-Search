# constants — 纯前端常量（代码常量档）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `ui.ts` | 纯前端 UI 阈值/层级：`QUESTION_CLAMP_THRESHOLD`(120)、`PANEL_GROUP_TITLE_MAX`(40)、`INFINITE_SCROLL_ROOT_MARGIN`('160px')、`THREAD_TITLE_MAX_LENGTH`(120)、`SOURCE_PILL_AVATARS_MAX`(3)、`HITL_SHEET_Z_INDEX`(45) 等层级表 |
| `errors.ts` | 错误码分支常量（`CONTENT_SAFETY_ERROR_CODE='403002'`）；只收敛前端分支判定用的具名引用，码表唯一事实源 = `docs/contract/api.md §0` + `types/api.d.ts` |
| `imageAttach.ts` | 附图守卫：`MAX_ATTACH_IMAGES=3`、`MAX_ATTACH_BYTES=5MB`、MIME 四值白名单 + `isAcceptedImageMime` 唯一判定入口 |

## 硬规则
1. 这里只放「代码常量」档：与环境无关的纯前端阈值/枚举，语义化命名并注明出处（契约章节或 REQ）。
2. 有 Nacos 键的阈值不放这里（配置三分法：改了不重启生效 → Nacos；敏感/部署绑定 → `.env`）。
3. 错误码不得在本目录新增码值：只在契约已有码上取具名常量。
