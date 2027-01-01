# deploy/nacos — Nacos 配置中心部署件

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `plugin-states.json` | `{"visibility:nacos": false}` 重置备源（运行态已由数据卷承载） |

## 硬规则
1. 运行态 `plugin-states.json` 在数据卷（`/data/plugin/plugin-states.json`），已摘除单文件只读挂载（防 JRaft 快照写回撞只读文件系统）；本仓库文件仅重置用，改卷内文件后须 recreate。
2. v3 控制台 `127.0.0.1:8081`（无 `/nacos` 路径）、HTTP OpenAPI 8849、gRPC 9849；固定 IP `172.31.0.10`（raft 持久化节点地址，换 IP 会初始化失败）。
3. 五 dataId 初值经 `scripts/nacos_init.py` 发布（`make nacos-init`，管理员凭据经环境变量注入）；运行态热更走 `scripts/hotswap_*.py` 单键合并，禁全量 FORCE 重发。
4. JVM 堆 256m/512m 是防同机 OOM 的既有裁决，勿随手抬。
