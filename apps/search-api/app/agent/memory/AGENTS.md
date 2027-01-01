# memory — 图侧记忆机制（短期记忆窗 / 显式指令判定 / 工具结果占位符化）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../../AGENTS.md](../../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `short_memory.py` | ADR-M3 短期记忆纯函数辅助（窗口过滤、摘要触发判定、删除规划、recall 块装配） |
| `explicit_directive.py` | 显式「记住…」指令超长的零 LLM 作废判定（500 字符上界规则） |
| `tool_placeholder.py` | deep 轮内工具结果占位符化中间件（`wrap_model_call`，确定性三级压缩） |

## 硬规则
1. 本包只放**图侧**记忆机制；业务留 `services/`，DTO 留 `schemas/`，数据访问留 `db/`。
2. 纯函数零 IO 零 LLM：LLM 调用归 `../nodes/summarize.py` / 服务层，本包只判定与规划。
3. 短期记忆参数源 = Agent Spec `memory.short_term`（缺省 `DEFAULT_WINDOW_TURNS=3`、`max_tokens_before_summary=4000`；`ADR_M3_ANSWER_HEAD_CHARS=500` 契约明文）。
4. `explicit_directive` 长度门单一事实源 = `state.EXPLICIT_DIRECTIVE_MAX_CHARS`（500）——只作废不放行。
5. `tool_placeholder` 仅改 LLM 视野（request 级），持久 state 零触碰；`enabled` 缺省 true、`keep_recent` 缺省 4。
6. 改窗口/摘要语义同步 [memory-data-model.md](../../../../../docs/contract/memory-data-model.md)，跑 `test_short_memory.py` / `test_memory_directive.py`。
