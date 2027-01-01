# internal — 沙箱专用内部中继路由

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../../AGENTS.md](../../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：给沙箱进程用的内部中继端点（`/internal/kb-image/{ticket}/...`），**非用户面 API、不入 OpenAPI、不入 api.md §6 总表**。

## 目录地图
| 文件 | 职责 |
|---|---|
| `kb_image.py` | 三端点：`GET .../{ticket}/lease`（换 24h 临时 URL）、`PUT .../{ticket}/original`（原图落桶）、`PUT .../{ticket}/content`（内容流式落 MinIO） |

## 硬规则
1. **票据即鉴权**：32 字节票据是唯一鉴权因子、无用户会话、单次使用、状态机绑定用途；失效一律 404 不区分原因。
2. **日志零票据**：`core/middleware/logging.py` 对 `/internal/kb-image/` 前缀做路径脱敏（票据段置 `***`），新增内部端点路径要沿用同前缀或补脱敏。
3. **`include_in_schema=False`**：不进公开文档；公网前阻断项——反代层禁止公网暴露 `/internal/` 前缀（[ARCHITECTURE](../../../../../docs/ARCHITECTURE.md) R51）。
4. 业务逻辑在 `services/kb_image_service.py`，本层只做路由与传输。
