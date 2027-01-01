# nodes — LangGraph 图节点（fast/deep/travel）

> 上级：[卡](../AGENTS.md)｜根级：[根](../../../../../AGENTS.md)｜优先级：根级铁律>本卡>上级

## 目录
|文件|职责|
|---|---|
|safety_check.py|首节点：输入安全L1（词表硬拦/PII/grey/拒答）|
|summarize.py|压缩：超阈值 LLM 摘要+RemoveMessage|
|fast_rewrite.py|改写+分类（decision 前置/light 瘦身/全职责）|
|web_search.py|Send 扇出搜索（冻结链并行/失败不终止）|
|kb_search.py|Send 扇出 KB 检索（双通道+filter_candidates）|
|kb_route.py|三档路由与供给 gate（纯函数）|
|kb_gate.py|HITL 门内单 query→Top K+多信号地板|
|kb_literal_vet.py|专名探测纯函数（字面验证腿）|
|hitl_override.py|hitl_scope_override 读/留痕（纯函数）|
|merge_dedupe.py|URL 去重+RRF 融合（纯函数/唯一汇聚）|
|fuse_rerank.py|KB 命中才 rerank、topN/snippet/来源/images 发射、纠错回边|
|synthesis.py|答案流式（越界引用剔除/字数上限/recall/兜底）|
|fast_file_gen.py|文件生成（synthesis 出口，失败留痕不置 degraded）|
|deep_planner.py|深度规划（子课题/大纲/分类/指代消解）|
|deep_research.py|deepagents 子代理并行（create_deep_agent）|
|deep_reflect.py|反思评审（_loop_continues 回路判据单点）|
|deep_supplement.py|gaps 定向补搜（零 LLM/三维去重/sources 续编）|
|deep_guards.py|writer 前检查点（取消/超时/预算 trip）+route_guards 三出口|
|deep_code_exec.py|可选代码执行（失败不阻断）|
|deep_writer.py|分节流式（只读摘要+元数据，节点名 "writer"）|
|deep_finalize.py|引用编号+[n]↔sources 双向核对+持久化（零 LLM/IO）|
|deep_degraded_writer.py|timeout/budget 降级报告（单次 LLM）|
|travel_intake.py|意图解析（L0 规则→L1 结构化→L2 缺项）|
|travel_orchestrate.py|统筹真件（create_deep_agent+四专家SubAgent+TravelExpertGate 收卡→TripPlan；无执行面=桩退化）|
|travel_experts.py|spec 工厂（白名单二次门/response_format 域卡）+TravelExpertGate（预算闸/重派/失败隔离/落盘持久化）|
|travel_writer.py|出票真件（markdown+[n]↔dataSources 对账+16000 硬帽+artifact 登记；失败=确定性兜底）|
|travel_conflict.py|冲突引擎（11 规则确定性+修复动作+≤3 轮复检；r4 高德耗时/独立预算）|

## 硬规则
1. **节点逐个闭环**：测试→实现→接图→Studio/Langfuse 观察→验收（DEV §5.4），禁批量；失败语义先红测。
2. 节点**纯函数**：只返增量 dict，零 DB/EventBus/落库；持久化归 TurnRunner。
3. 依赖显式注入（configurable），不连全局；模型走 llm.py/build_light_model，提示词 resolve_prompt+render_prompt。
4. 失败注入 errors[]+stage(...,failed) 留痕；仅 timeout｜budget｜source_failure 置 degraded。
5. token/thinking 走 messages 流；custom 信号经 graphs/signals.py 发射。
6. 改节点同步 stage_key/信号序到 api.md §7.2/§7.4，跑 test/unit/test_<node>.py
