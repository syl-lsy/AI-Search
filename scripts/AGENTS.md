# scripts — 运维、回填、评测与一次性探针脚本

> 上级：[../AGENTS.md](../AGENTS.md)（根级）
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 分类 | 文件 | 职责 |
|---|---|---|
| Nacos 发布族 | `nacos_init.py` | 五 dataId 初值发布（已存在且内容不同默认跳过，`NACOS_INIT_FORCE=1` 才覆盖） |
| | `hotswap_memory_prompts.py` / `hotswap_spec_memory.py` / `hotswap_fast_rewrite_filegen.py` / `hotswap_m7_filegen.py` / `hotswap_travel_seed.py` / `hotswap_travel_prompts.py` / `publish_b14_nacos.py` | 单键/单节合并热更（运行态为基底，保留手动热更键；默认 DRY_RUN） |
| KB 回填 | `kb_es_backfill.py` / `kb_embedding_backfill.py` / `build_es_jieba_plugin.sh` | ES 四模式（backfill/rebuild/audit/hash-realign）、零向量回填、jieba 插件构建 |
| 测试辅助 | `run_changed_tests.py` | 按 git 变更跑关联测试（`make test-changed`） |
| 联邦工装 | `check_agents_md_drift.py` | AGENTS.md 联邦漂移检测（目录地图/缺卡/体量红线/断链/根卡导航；exit 1=有漂移；入口 `make agents-drift`） |
| 评测 | `mdq3_eval.py` / `mdq3_run_batch.py` / `validate_w0_evalset.py` | MDQ-3 抽取评测、W0 评测集校验；`eval/` 子目录见其卡片 |
| HITL/decision 分析 | `analyze_hitl_shadow.py` / `export_decision_divergence.py` / `fill_gate_zones_calibration.py` / `score_decision_golden.py` / `score_light_baseline.py` | shadow 标定、分歧样本导出回写、门区回填、金标/baseline 判分 |
| 一次性探针 | `probe_*.py`（12 个） | 真机探针，跑完证据归档 `docs/research/` |
| 基建烟测 | `infra_smoke/`、`eval/` | 见各自 `AGENTS.md` |

## 硬规则
1. 一律从仓库根以 `uv run --package search-api python scripts/<x>.py`（或 `python3`）运行；每个脚本头部 docstring 写明用途与前置；`scripts/` 纳入 `make typecheck-backend`（pyright+ruff）。
2. **Nacos 热更只用单键合并脚本，禁 `NACOS_INIT_FORCE=1` 全量重发**（会覆盖运行态手动热更键）；凭据经 `NACOS_INIT_USER/PASS` 环境变量注入，缺省 DRY_RUN，发布后回读校验。
3. 回填/写操作脚本须幂等或带显式 flag；embedding 回填是计费面，先确认目标库与范围；SQL 一律参数绑定。
4. 探针脚本只读优先，写面须自守卫（如 `*_test_db` 库名检查、只读 SQL 守卫）；证据落 `docs/research/` 或 `docs/evals/`。
5. 凭据不打印、不落盘（根级安全铁律）；一次成功即走，不带死代码。

## 改动流程 / 命令
```bash
make nacos-init                                              # 五 dataId 初值
make kb-es-backfill ARGS="--mode audit"                      # KB ES 回填/重建/审计
make test-changed                                            # 变更关联测试
```
