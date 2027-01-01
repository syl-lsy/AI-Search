# utils — 纯函数工具

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `guards.ts` | 无类型边界守卫：isRecord/isAppLocale/isChatModelKey/isOnConflictStrategy/isThemePreference/parseStoredFlag/isUuid/isHttpUrl/isArtifact* 等 |
| `anchors.ts` | 锚点 `turn-{turnId}-q` → turnId |
| `artifactDisplay.ts` | 产物展示：formatBytes/formatArtifactTime/isArtifactDownloadPath（形态守卫） |
| `kbDisplay.ts` | KB 六态投影：stepperNodes / parseFailStage |
| `threadDisplay.ts` | 线程展示：modeBadgeClass/modeBadgeText/relativeTime（词条注入，零 i18n 依赖） |
| `dateGroups.ts` | 逐日分组（今天/昨天/本年/往年；Intl 本地化） |
| `exportThread.ts` | 会话导出/分享（本地 .md、会话链接、downloadMarkdown；零网络） |
| `clipboardImages.ts` | 粘贴图片解析（DataTransferItem 投影 → MIME 过滤 → ≤3 张） |
| `compressImage.ts` | 选择/粘贴图片压缩（canvas ≤1MB data URL；GIF 走 FileReader 原样） |

## 硬规则
1. 纯函数优先：零网络、零 store 依赖，词条经参数注入（可独立单测）。
2. 无类型边界收窄一律走 `guards.ts`，不重写守卫。
3. 路径形态守卫用具名函数（isArtifactDownloadPath/isHttpUrl 等），不散写正则。
4. 浏览器 API（canvas）隔离在 canvasOps 缝内，测试经 vi.mock/vi.spyOn。
