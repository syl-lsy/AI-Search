# apps/search-api/test/integration — 真实依赖集成测试

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `test_*.py`（约 72） | 真库/真依赖联装用例（KB/ES/Nacos/HITL/deep 等） |
| `conftest.py` | `.env.test` DB_ 组强注入、建库+pgvector+alembic、ASGI 客户端、`migrated_db`/`db_truncate` fixture |
| `stub_flow.py` | 桩流假图（脚本化 §7.4 事件序列，零 LLM/零网络） |

## 硬规则
1. 连接只取仓库根 `.env.test` 的 `DB_` 前缀并强注入 `os.environ`（覆盖 shell 残留）；不整文件 `load_dotenv`，防真密钥泄漏污染 unit 断言。
2. 缺 `.env.test` / 缺变量 / 测试库不可达时 `requires_db` 用例 `pytest.skip`（不红）；`.env.test` 库名与开发库同名直接 fail 停手。
3. sessionstart 先取 `_test_db_lock` 独占锁（与 e2e 不可并发），用后 TRUNCATE；等待轮次终态用 `TURN_COMPLETION_TIMEOUT_S=120s`。
4. 断言结构不断言文案；确定性协议用例用 `stub_flow.py`，真链留给 e2e。

## 改动流程 / 命令
```bash
make test-integration   # 含 -rP 输出
# 等价：uv run pytest apps/search-api/test/integration/ -q -rP
```
