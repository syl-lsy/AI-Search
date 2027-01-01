# deploy — 基础设施 compose 栈与各服务配置

> 上级：[../AGENTS.md](../AGENTS.md)（根级）
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `docker-compose.yml` | S0 基建栈：postgres(pgvector:pg17)/minio/nacos(v3.2.4-slim)/langfuse-web+worker+clickhouse/redis/litellm(db)/crawl4ai/searxng/elasticsearch/opensandbox |
| `postgres/` | `init.sh` 首次初始化三库三角色+pgvector |
| `minio/` | `policy.json` 三桶最小权限 |
| `nacos/` | `plugin-states.json` 重置备源 |
| `litellm/` | `config.yaml` 别名与 fallbacks + `litellm_callbacks.py` |
| `searxng/` | `settings.yml` 搜索兜底链首配置 |
| `es/` | Dockerfile + 自构建 jieba 插件 + PROVENANCE |
| `sandbox/` | OpenSandbox 配置与派生镜像（python-node / docs） |

## 宿主端口（全部绑 127.0.0.1）
postgres 15432、minio 9100/9101、nacos 8081/8849/9849、litellm 4100、langfuse-web 3100、redis 16379、sandbox 8801、crawl4ai 11235、searxng 18080、ES 19200。backend 8300 / frontend 5173 为本机进程（不在 compose）。

## 硬规则
1. **compose 必须从仓库根跑且带 `--project-directory .`**（`make infra-up|down|ps|logs` 已封装）；裸调会在 `deploy/` 找 `.env` 与解析相对路径，必错位。
2. **单文件 bind 挂载修改后必须 `up -d --force-recreate <服务>`**（macOS 编辑器 rename 换 inode 致容器内旧文件解链 FileNotFoundError，restart 无效）。例外：litellm `config.yaml` 已目录级挂载（改 YAML 即生效，改 callbacks 模块须 restart）；nacos `plugin-states.json` 已由数据卷承载；sandbox toml / searxng settings / es 仍为单文件挂载。
3. 容器侧密钥一律 `${VAR:?}` fail-fast 经仓库根 `.env` 注入，密钥纪律见根级；镜像锁 tag/digest，不落 latest（ADR-014）。
4. 起栈顺序：`make preflight`（端口空闲）→ `python3 scripts/infra_smoke/gen_env.py` → `make infra-up` → `make smoke-infra`（八组件）→ `make nacos-init`（五 dataId 初值，默认防覆写、`NACOS_INIT_FORCE=1` 才覆盖）。
5. 端口/拓扑/卷/数据卷以 `docs/ARCHITECTURE.md` §5 为契约，改动须同步 `.env.example` 与契约文档（契约冻结见根级）。
6. 改任一服务配置前先读对应子目录 `AGENTS.md`。

## 改动流程 / 命令
```bash
make preflight
make infra-up / infra-ps / infra-logs / infra-down
make smoke-infra
make nacos-init
```
