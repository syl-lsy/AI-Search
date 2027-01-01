# prompts — 提示词解析与渲染（内置默认 → Nacos 快照 → Jinja2 子集）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../../AGENTS.md](../../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `__init__.py` | 解析与渲染：`BUILTIN_PROMPT_FILES`、`load_builtin_prompt`、`resolve_prompt`、`render_prompt`、`PROMPTS_DATA_ID` |
| `common/` | 跨模式提示词：type_rules、citation_rules、safety_check、safety_reply、vision_extract |
| `fast/` | rewrite、rewrite_full、synthesis、followups、decision_questions_json |
| `deep/` | planner、subagent_system、reflect、report_writer、degraded_writer |
| `file_gen/` | script_writer + guide_pdf/docx/xlsx |
| `kb/` | image_caption |
| `memory/` | extract、consolidate、profile_update |
| `travel/` | intake_parse；批次 4：expert_orchestrator/transport/hotel/attraction/dining（领域规则+response_format 卡 schema 对齐）+ writer_system（TripPlan→markdown 表格答案） |

## 硬规则
1. **三层分工**：内置默认（本目录同名 `.txt`，键→相对路径登记在 `BUILTIN_PROMPT_FILES`，是 Nacos 不可用/键缺失时的回落）→ 运行时值（Nacos `ai_search.agent.prompts.json` 快照，`AssetCenter` 内存快照非网络 IO，**轮内冻结**）→ 渲染（Jinja2 子集：仅 `{{var}}` 整体替换；缺变量/未知占位符 fail-fast 抛 `PromptRenderError`）。
2. 新增/改键必须**三源同步**：本目录内置文件 + `config_center/defaults.py` 的 `PROMPTS_CONFIG` + `scripts/nacos_init.py`（`test/unit/test_prompts.py` 锁死双源一致性），并同步 nacos-config.md §1 与占位符契约。
3. 纯 JSON 无占位符键（如 `fast.decision.questions_json`）不经 `render_prompt`，消费方直读。
4. 改提示词先补 fixture 测试与评测对比，再热更上线；运行态发布走 `scripts/hotswap_*.py` 单键合并路线，**禁用 FORCE 全量重发**（会冲掉运行态手动键）。
5. 改提示词不直接改 Nacos 运行态；单测里提示词键缺失应按契约回落内置并告警。
