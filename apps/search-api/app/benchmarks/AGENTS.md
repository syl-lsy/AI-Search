# benchmarks — 离线评测 / 基准资产（数据集播种、评测管线、判分与报告）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `cli.py` | 评测 CLI（sync/run/report/contam/judge-probe/probes/experiment 子命令；未实装项如实返回退出码 2） |
| `pipeline.py` | 六段管线编排（datasets_io.sync → run_turn → judges → write_scores → write_tables → compare） |
| `mirror.py` | eval_runs / eval_items 行构造与 ORM 落库（**编排面零 SQL，SQL 全收口于此**） |
| `capture.py` | 判分输入装配（`assemble_judging_input` / `build_compact_projection`）与 `eval_capture` contextvar |
| `state_machine.py` | 三态状态机（passed/failed/not_applicable，内部 judge_error 不计分母） |
| `report.py` | 对比报告（**禁跨维度聚合**，任何 total 字段违规即抛 `AggregationNotAllowedError`） |
| `judges/` + `prompts/` | 六维度判分函数（agent_loop/injection/instruction/completeness/citations/faithfulness/contextual）与判分提示词 |
| `judge_client.py` | JudgeClient 判分调用（经 litellm 网关，schema 重试 2 次） |
| `contamination.py` / `setops.py` / `probes.py` | 污染块名单过滤、检索集合运算、探针族纯函数分析 |
| `datasets_io.py` / `experiment_runner.py` / `seed_online_eval_dataset.py` | 数据集快照 IO（加密集仅内存解密）、实验子进程 runner、线上评估数据集播种 |
| `benchmark_blocklist.json` | 污染块名单屏蔽 URL 前缀（`blocked_prefixes`） |
| `judge_models.json` | 判分模型路由配置（`default` / `local`） |

## 硬规则
1. `eval-*` 全族**不进 CI**，人工经 Makefile 触发（`make eval-sync|eval-run|eval-report|eval-contam|eval-judge-probe|eval-probes`）；单元测试只覆盖纯函数与装配契约。
2. SQL 查询全部收口 `mirror.py`，编排面零 SQL token；写库为 async ORM 路径。
3. 报告红线（A33）：**禁止任何跨维度求和/加权/总计**，单维度内计数合法；`not_applicable`/`judge_error` 不进分母。
4. 判分 LLM 经 `JudgeClient` 注入（unit 全 mock 零网络）；加密数据集（`browsecomp_zh`）明文只在内存、零落盘零入 git。
5. 评测轮副作用纪律：清理自建线程/turn、`hitl.*` 必须 false|shadow、override 轮不进分母。
6. 数据集快照与元数据在仓库根 `scripts/eval/`（`datasets/<name>/{meta.json,items.jsonl}`、`probes/`）；改判分维度需同步 data-model.md §1.10 基准枚举与契约。
