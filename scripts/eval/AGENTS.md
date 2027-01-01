# scripts/eval — 评测入口、评分器与评测数据集

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `run.py` | 薄入口，委托 `app.benchmarks.cli` |
| `retrieval_quality_scorer.py` | W0 检索质量评分器（NDCG@10/MRR@10/Recall@10，只算分不跑检索） |
| `run_kb_oov_probe.py` | 语料外专名探针（只读，运行时 SQL 只读守卫） |
| `seed_kb_oov_fixture.py` | OOV 夹具 seed/clean（仅 `*_test_db` 库，独占窗） |
| `sample_snapshots.py` | 一次性数据集快照采样（含密文数据集） |
| `datasets/` | 七组快照数据（chinese_simpleqa/webwalkerqa_zh/browsecomp_zh/deepresearch_bench_zh/xbench_deepsearch_2510/injection_probe/kb_golden），数据归档不另建卡 |
| `probes/` | 探针用例 JSON（direct/guard/language/recall/kb_oov） |

## 硬规则
1. 评测经 `make eval-sync|run|report|contam|judge-probe|probes ARGS=...` 人工触发，不进 CI；子命令实现在 `app/benchmarks/cli.py`。
2. `datasets/` 为快照数据：密文数据集保留 canary、解密只在运行时内存；改动须同步 `meta.json` 的 revision 证据。
3. `seed_kb_oov_fixture.py` 写操作强守卫库名 `*_test_db` 且须先确认无 pytest 会话在用测试库；跑完 `--clean`。
4. 评测用例数据入 git、不进任何提示词；密钥不回显（根级安全铁律）。
