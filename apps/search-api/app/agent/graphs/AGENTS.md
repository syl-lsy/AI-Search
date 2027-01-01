# graphs — LangGraph 图编排层（主图壳+模式子图+路由表+信号契约）

> 上级：[卡](../AGENTS.md)｜根级：[根](../../../../../AGENTS.md)｜优先级：根级铁律>本卡>上级约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `main.py` | 主图壳 `MainState`：START→`safety_check`→`summarize`→条件边 `route_by_mode` 分发子图；双层路由兜底 |
| `registry.py` | `GRAPH_REGISTRY={fast,deep,travel}` + `BUILTIN_ROUTING` / `BUILTIN_DEFAULT_MODE="fast"` / `DEFAULT_GRAPH` |
| `fast.py` | fast 子图：rewrite → Send 扇出 web_search/kb_search → merge_dedupe → fuse_rerank →（纠错回边）→ synthesis →（可选 file_gen） |
| `deep.py` | deep 子图：planner → research → reflect ⇄ supplement → guards →（可选 code_exec）→ writer → finalize ／降级 → degraded_writer |
| `travel.py` | travel 子图：intake→orchestrate（create_deep_agent 统筹，FS 收窄 {task, read_file}）→conflict_check⇄resolve（round<3 回路）→writer——五节点全真件；关闸/无执行面=批次 2 直通退化（G3：test_travel_stub_graphs 零改动绿） |
| `regenerate.py` | fast 「仅重新生成」单节点微图（只挂 synthesis） |
| `deep_regenerate.py` | deep 「仅重新生成」微图（START → writer → finalize ｜ fallback_done） |
| `signals.py` | custom 信号 schema 与发射助手（stage/sources/images/thinking 等） |
| `__init__.py` | 包导入即注册 Studio Langfuse hook（`STUDIO_LANGFUSE` 门控） |

## 硬规则
1. **主图拓扑约定**：`route_by_mode` 读轮内 `state.spec.routing` 快照 ∩ `GRAPH_REGISTRY` 分发，无 LLM、无 IO、亚毫秒、不发任何信号；路由表 `{mode: graphName}`，value 必须是 registry 键。
2. **双层兜底**：① `routing` 缺失/校验失败 → `BUILTIN_ROUTING` + `BUILTIN_DEFAULT_MODE` + WARNING 一次；② mode 行缺失或指向未注册图名 → 经 `modes[default_mode]` 解析 + WARNING 一次。兜底不重写 `turns.mode`（审计口径）。
3. **扩展新图两步**：`registry.py` 加注册行 + `spec.routing.modes` 热更加映射；主图拓扑零改动；`langgraph.json` 各入口模块级 `graph` 可导入（import 一次=编译一次，进程内单例复用，不在 lifespan 重复编译）。
4. `regenerate.py` / `deep_regenerate.py` 的微图**不进** `GRAPH_REGISTRY`（mode 路由面，regenerate 非用户 mode）。
5. `done` 不由图发射（归 TurnRunner 落库后自发布）；token/thinking 走 messages 流（仅 synthesis/writer 节点帧放行），其余信号经 `get_stream_writer()` 发 dict；`thinking_reset`/`rerank_scores` 为内部控制信号。
6. 节点名与 stage_key 解耦（deep writer 节点名注册为 `"writer"`，是 messages 门控判据对齐面）。
7. 改拓扑或信号顺序须同步 [docs/ARCHITECTURE.md](../../../../../docs/ARCHITECTURE.md) §4、[docs/contract/api.md](../../../../../docs/contract/api.md) §7.2/§7.4 并补/改单测（`test_stub_graphs` 等）；验证 `make test` + `make test-e2e`。
