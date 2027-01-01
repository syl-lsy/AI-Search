# apps/search-api/test/unit — 全 mock 零网络单测

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `test_*.py`（约 225） | 对齐被测模块的单测（如 `test_config_center_validator.py` ↔ `app/config_center/validator.py`） |
| `conftest.py` | 导入期 `LOG_FILE_DIR=tmp/logs` 隔离、`log_records` 捕获 fixture、URL 护栏 DNS 离线 resolver |
| `turn_fakes.py` | 跨模块共享假体单一事实源（不在测试模块间互 import 私有 helper） |

## 硬规则
1. **零网络**：全 mock，不碰真库/真外部服务；新共享假体收敛到 `turn_fakes.py`（无 `test_` 前缀不被收集）。
2. **不装载 `.env.test`**：密钥默认空断言依赖此口径，禁止在 unit 内读真密钥。
3. 日志/临时文件落 `tmp/logs`（已 gitignore），不得污染仓库根 `logs/`。
4. LLM 结构化输出用 fixture；断言结构不断言文案。
5. 先红后绿（根级 TDD 纪律）。

## 改动流程 / 命令
```bash
make test-unit
# 等价：uv run pytest apps/search-api/test/unit/ -q
```
