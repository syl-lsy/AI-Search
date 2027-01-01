# apps — uv workspace 成员服务目录

> 上级：[../AGENTS.md](../AGENTS.md)（仓库根，即根级）｜根级：[../AGENTS.md](../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `search-api/` | 唯一成员服务（FastAPI + LangGraph，包名 `search_api`），自带 `pyproject.toml` / `alembic.ini` / `migrations/`；细读 `search-api/AGENTS.md` |

## 硬规则
1. 本目录只放可独立部署的服务；每个成员自带 `pyproject.toml`（依赖 `==` 锁定）与自己的 `migrations/`。
2. 根 `pyproject.toml` 仅做 workspace 定义（`members = ["apps/*"]`，虚拟根不声明 `[project]`，否则 `uv sync` 不装成员依赖），成员依赖不进根。
3. 新增服务 = 在 `apps/` 下建子目录并补齐 `pyproject.toml`，保持命令从仓库根通过 `Makefile` 运行。
4. 服务内分层（api / services / agent / config_center 等）见 `search-api/AGENTS.md` 及其子卡。
