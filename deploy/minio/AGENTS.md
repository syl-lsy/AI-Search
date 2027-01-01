# deploy/minio — 对象存储桶策略

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `policy.json` | Service Account 最小权限策略：`ai-search-snapshots` / `ai-search-kb` / `langfuse` 三桶 Get/Put/Delete/List 等动作 |

## 硬规则
1. 三桶首次建桶为手工步骤（`minio_smoke.py` 对未建桶报 pending 不算部署失败）。
2. 修改 `policy.json` 后须 recreate minio 生效；策略只覆盖三桶，扩桶须同步策略与 `.env.example`。
3. 宿主端口 9100（S3 API）/9101（console），均绑 127.0.0.1；凭据经 `.env` 注入，密钥纪律见根级。
4. compose 镜像为 chainguard digest 钉版，升级走增量 diff 并留档（ADR-014）。
