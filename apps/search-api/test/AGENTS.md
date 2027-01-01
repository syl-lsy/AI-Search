# apps/search-api/test — 后端三层测试与共享夹具

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `unit/` | 全 mock 零网络单测（约 225 个 `test_*.py`） |
| `integration/` | 真实依赖集成测试（约 72 个 `test_*.py`，读仓库根 `.env.test`） |
| `e2e/` | 真服务子进程 :18000 的真链契约测试（10 个 test 文件） |
| `fixtures/` | 跨层共享基线夹具（决策题/黄金集 G3 基线/提示词对照等 JSON·JSONL） |
| `_test_db_lock.py` | 测试库会话独占锁（flock `/tmp/ai_search_test_db.lock`） |

## 硬规则
1. **三层判据**：unit 不装载 `.env.test`、不碰库；integration 只读仓库根 `.env.test`（由 `.env.test.example` 复制，不入库），缺文件/缺凭证按需 `pytest.skip`；e2e 在 `conftest` 中重建测试库 + `alembic upgrade head` + 种子用户后拉起服务子进程。
2. **并发互污治本**：integration 与 e2e 共用同一测试库，sessionstart 必须先 `acquire_test_db_lock()`（flock 串行，进程退出自动释放）；unit 不碰库不加锁。
3. **先写测试再实现**（根级 TDD 纪律）；unit 层 LLM 全 mock（结构化输出用 fixture）；integration/e2e 断言结构不断言具体文案；e2e 只压端到端硬约束。
4. **覆盖率 80% 门禁**计 unit+integration，e2e 不计入（根级门禁）；`make test` 为完成判据，`make test-changed` 只是开发期快速回归、替代不了门禁。
5. **真环境时延属正常**：e2e 真 LLM 单轮数十秒至数百秒（fast 39~49s/轮、deep 长链数百秒）；环境性 flaky（搜索真源瞬态/零源轮）先单跑复验甄别，不直接判回归。
6. `fixtures/` 是跨层共享基线，改动必须同步引用它的单测/守卫（如查 `grep -rn "fixtures/" test/`）。

## 改动流程 / 命令
```bash
make test              # 后端 unit+integration + 覆盖率门禁
make test-unit
make test-integration  # -rP 显示 passed 捕获输出
make test-e2e          # 真服务真库真 LLM，不可与 integration 并发
make test-changed      # 按 git 变更跑关联测试（scripts/run_changed_tests.py）
```
命令一律从仓库根执行（根级规范）；新增测试前先读对应层的 `AGENTS.md` 与 `conftest.py` 头注。
