# agent — LangGraph Agent 运行时 (主图壳 + 模式子图 + 节点/工具/提示词/安全支撑)

> 上级: [../AGENTS.md](../AGENTS.md)｜根级: [../../../../AGENTS.md](../../../../AGENTS.md)｜冲突优先级: 根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
子卡: [graphs](graphs/AGENTS.md) 主图壳 main + 模式子图 fast/deep/travel + regenerate 微图 + registry/signals; [nodes](nodes/AGENTS.md) 图节点; [tools](tools/AGENTS.md) 工具注册表/工具面(含 [travel/](tools/travel/AGENTS.md)); [safety](safety/AGENTS.md) 输入安全 + 内容侧护栏(PII/词表/URL 校验/注入过滤); [memory](memory/AGENTS.md) 短期记忆窗/显式指令判定/工具结果占位符化; [prompts](prompts/AGENTS.md) 三层解析(.txt → Nacos 快照 → Jinja2 子集); [context](context/AGENTS.md) 上下文成品块; [skills](skills/AGENTS.md) 技能包(占位)。

根模块: `state.py` 图状态(MainState 薄壳 + FastState/DeepState + QueryType/SearchStrategy 枚举); `mode.py` mode 判定单点 helper(is_*_mode / first_stage_key_for_mode / travel_enabled_from_spec); `guards.py` 图级可靠性(取消感知/RetryPolicy/分级超时/TurnDeadline/错误三档/ContentRejectedError·TurnCanceledSignal); `external_content.py` 包裹 helper(属性 helper 转义, 内容调用方转义); `evidence_slice.py` 证据切片单一事实源(先截断后转义); `observability.py` 评估 metadata(with_eval_metadata/sources_compact); `travel_middleware.py` 专家 middleware 六件装配(官方三件 + 自研三件)+ GENERATION 投影; `llm.py` chat 强模型工厂(resolve_chat_alias/resolve_thinking/build_chat_model); `decision_client.py` SystemOne 决策客户端(ADR-016); `structured_reasoning.py` unwrap_structured; `vision_note.py` 附图转写块(顺序锁: 过滤→转义→包裹)。

## 硬规则
1. 分层/依赖方向同上级 1-2; 补充: 图只经 `services/`(TurnRunner)消费, 节点纯函数只返回增量 dict, 图内零 DB, 零 EventBus。
2. 图编排按 ADR-012: fast/deep/travel 是**子图**, 主图壳 `graphs/main.py` 仅路由(亚毫秒, 零 LLM·IO·SSE); 扩展新图 = `registry.py` 加行 + `spec.routing` 热更两步, 主图拓扑零改动。
3. 配置/提示词/模型映射/Agent Spec 走 Nacos 热更; 轮内消费**轮内快照**(`state.spec`/`chat.options`, OQ-11 热更仅对新轮生效); 不写死模型名/提示词/阈值。
4. 外部内容一律 `<external_content>` 包裹; 内容侧护栏顺序锁: 过滤先于转义包裹(见 `safety/`)。
5. mode 禁用 `== "deep"`/`!= "deep"` 字面比较, 一律走 `mode.py` helper(防 travel 第三值被误吞)。
6. 版本锁定例外见上级硬规则 3; 覆写上游私有 API 的模块升级前先跑护栏单测。
7. 节点逐个闭环(测试→实现→接入图→观察→验收), 禁批量; 测试在 `test/{unit,integration,e2e}`, 命令仓库根 `make`。
8. 契约见 [docs/contract/](../../../../docs/contract/api.md)(REST/SSE/DDL/Nacos 键/前端映射), 结构决策见 [ARCHITECTURE](../../../../docs/ARCHITECTURE.md)。
