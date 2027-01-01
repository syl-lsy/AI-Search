# v1 — 用户面 API v1 路由

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../../AGENTS.md](../../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

一句话职责：`/api/v1` 下十个按域一文件的路由模块，零业务逻辑（见 [../AGENTS.md](../AGENTS.md)）；唯 `health.py` 无前缀。

## 目录地图
| 文件 | 职责 |
|---|---|
| `threads.py` | 建线程+首问轮、列表/详情/追问/更新/删除；并发裁决 409001 与提交时序注记 |
| `turns.py` | 轮详情、SSE 流、取消、审批裁决、反馈、regenerate |
| `kb.py` | KB 上传/URL 收藏/列表/详情/删除/导入任务 |
| `kb_images.py` | KB 图片代理（ETag/304、流式逃逸信封） |
| `memory.py` | 记忆 settings/items/profile/jobs（写面 403001、export 免信封） |
| `models.py` | 模型切换器（读 `model.mapping`，label 常量） |
| `sources.py` | 深度轮来源快照（MinIO 预签名/摘录） |
| `artifacts.py` | 产物列表 + 下载（FileResponse 设 `is_stream`） |
| `preferences.py` | travel intake「提问后继续」开关 GET/PUT `/preferences/travel-intake`（读不写缺省 false，StrictBool 写面，依赖缝延迟 import） |
| `health.py` | 双探针 `/health`、`/health/ready`（无前缀；四组件并行探活） |

## 硬规则
1. 模块文件头即规范——改 `threads.py`/`turns.py` 并发时序、`kb_images.py` 响应头、`health.py` 探针纪律，先读 docstring。
2. 端点总表以 [api.md](../../../../../docs/contract/api.md) §6 为准；改路径同步契约。
3. 流式/文件响应设 `request.state.is_stream = True`；health 不在 `/api/` 前缀内。
