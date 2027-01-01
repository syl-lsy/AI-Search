# deploy/postgres — 数据库首次初始化

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `init.sh` | 首次启动建三角色/三库（`ai_search`/`langfuse`/`litellm`，owner 同名）+ `ai_search` 装 pgvector |

## 硬规则
1. 仅在数据目录为空的首次启动执行（官方镜像 entrypoint 语义）；已初始化后改脚本不生效，需重建卷（自担删库风险）。
2. 密码只取容器 env（`.env` 经 compose 注入），禁止写死、脚本不回显；缺变量 `:?` fail-fast。
3. 新增库/角色/扩展须同步 compose、`docs/ARCHITECTURE.md` §5 与 `.env.example`。
4. 宿主端口 15432（127.0.0.1）；测试库由测试 conftest 另建，不在本脚本范围。
