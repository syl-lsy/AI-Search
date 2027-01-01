# deploy/searxng — 自部署搜索兜底链首

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `settings.yml` | SearXNG 叠加式最小配置（`use_default_settings: true`） |

## 硬规则
1. `search.formats` 必须含 `json`（缺则 JSON API 403）；`limiter: false`、`image_proxy: false`（纯内网 API 场景）。
2. secret 不落仓库：经 `.env` `SEARXNG_SECRET` 注入（镜像对默认 `ultrasecretkey` 硬拒绝启动）；密钥纪律见根级。
3. 单文件 bind 挂载：改 `settings.yml` 后必须 `up -d --force-recreate searxng`（restart 无效）。
4. 镜像锁 tag `searxng/searxng:2026.9.8-3fdc6d753`，不落 latest；宿主端口 18080。
5. 已知残余风险：上游 google cse 单引擎供货（见 `docs/ARCHITECTURE.md` R12），回退门 `searxng.enabled=false`（Nacos）。
