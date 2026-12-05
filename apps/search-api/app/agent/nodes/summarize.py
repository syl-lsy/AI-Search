"""summarize 节点（M5 批次 2a——ADR-M3 摘要节点，主图壳 safety_check 之后、路由之前）。

**拓扑落位（ADR-M3「summarize 节点」+ R14 持久面约束的交集）**：RemoveMessage 删除
必须落在**跨轮持久的父通道**（checkpointer ns="" thread_id=threads.id）——子图级节点
的 messages 更新经投影回父通道时是整表 upsert（缺席 id 不会被父 add_messages 删除），
故节点挂主图壳：START → safety_check（B13 Layer 1 前置不变——拒答轮先于压缩短路，
拒绝轮零压缩开销）→ **summarize（普通边；无需压缩时纯直通 {} 零信号零 SSE 变化，
safety_check 直通先例同款）** → route_by_mode 条件边（函数与 targets 零改动）。

行为（ADR-M3 决策行）：state.messages 估算 token 超
`spec.memory.short_term.max_tokens_before_summary`（缺省 4000，OQ-11 轮内快照）→
**一次 LLM 调用**（`build_chat_model('chat-speed', thinking='off')`——批次 0 钉版：
别名≠腿、管道默认 off；MQ-3 记忆抽取族同 Speed 档）产 running summary；成功 →
`{"summary": 新摘要, "messages": [RemoveMessage...]}`——RemoveMessage 只删「最近
window_turns 对」之外的旧消息（short_memory.plan_summarize_removals）；失败 →
**返回 {} 不抛**：保留原消息、不阻塞主链路（memory-api.md §0「记忆子系统故障降级
原则」——记忆是增强层而非依赖层；WARN + Langfuse 留痕：LLM 调用带 config callbacks，
失败 generation span 同 trace 可查）。

零 SSE 事件面：无 emit_stage 调用；updates 帧仅在触发轮携带 summary/messages 键
（TurnRunner final_state 合并不消费该两键——答案口径零变化）。
阶段 2 恢复轮（approval_choice 在场）与 HITL 手动重选轮（hitl_scope_override 在场）
跳过压缩——恢复链路不加 LLM 段（普通轮的压缩在阶段 1 首个节点已完成）。
"""

import asyncio
from typing import Any

from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableConfig

from app.agent.guards import ensure_not_canceled
from app.agent.llm import build_chat_model
from app.agent.graphs.signals import emit_stage  # noqa: F401 —— 契约锚（本节点零发射）
from app.agent.memory.short_memory import (
    max_summary_tokens,
    max_tokens_before_summary,
    plan_summarize_removals,
    should_summarize_messages,
    summary_context_block,
    window_turns_from_spec,
)
from app.core.logger import AgentLog

__all__ = ["build_summarize_model", "summarize"]

#: 摘要模型别名（批次 0 钉版 / MQ-3：记忆族走 Speed 档轻量 flash）
SUMMARIZE_ALIAS = "chat-speed"

#: 摘要提示词（节点侧代码模板——reflect 配额引导先例同款；零 Nacos 新键零发布）。
#: 只压缩对话历史本身；恒等红线（REQ-030 记忆写作语义）：保留问题与结论对应关系，
#: 不新增不编造；输出即纯摘要正文。
_SUMMARY_PROMPT = (
    "请把以下对话历史压缩为一份简明的上下文摘要（不超过 {max_tokens} token），"
    "供后续对话作为背景参考。要求：\n"
    "1. 逐轮保留「用户问过什么、得到过什么结论」的对应关系；\n"
    "2. 只压缩、不新增：不得编造对话中不存在的事实；\n"
    "3. 保留对后续追问有价值的关键实体、数字、决定与未决问题；\n"
    "4. 直接输出摘要正文，不要解释、不要标题、不要逐轮编号列表以外的修饰。"
)


def build_summarize_model() -> Any:
    """摘要 LLM 工厂（thin wrapper——单测 monkeypatch 缝）：chat-speed + thinking off。"""
    return build_chat_model(SUMMARIZE_ALIAS, thinking="off")


async def summarize(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """主图壳压缩节点：未达阈值纯直通 {}；达阈值单次 LLM 压缩 + RemoveMessage 旧消息。"""
    ensure_not_canceled(config)

    messages = state.get("messages") if isinstance(state, dict) else None
    spec = state.get("spec") if isinstance(state, dict) else None
    spec = spec if isinstance(spec, dict) else {}
    # 阶段 2 恢复轮 / HITL 重选轮跳过（恢复链路零 LLM 增量段）
    if state.get("approval_choice") or state.get("hitl_scope_override"):
        return {}
    threshold = max_tokens_before_summary(spec)
    if not should_summarize_messages(messages, threshold):
        return {}

    window_turns = window_turns_from_spec(spec)
    prior_summary = str(state.get("summary") or "").strip()
    # P2-1（批次 2b §11 清偿）：摘要长度预算读 spec.memory.short_term.max_summary_tokens
    # （缺省 400，OQ-11 轮内快照——原硬编码 400 使该 spec 键成死键；spec 覆盖生效
    # 测试见 test_summarize_node）
    prompt = _SUMMARY_PROMPT.format(max_tokens=max_summary_tokens(spec))
    convo: list[Any] = [SystemMessage(content=prompt)]
    if prior_summary:
        convo.append(SystemMessage(content=summary_context_block(prior_summary)))
    if isinstance(messages, list):
        convo.extend(messages)
    try:
        model = build_summarize_model()
        # 30s 包络（deep degraded_writer 先例——thinking off 包络驱动）：摘要压缩
        # 不得吞吃轮预算（astream 段 asyncio.timeout 兜底之前的软防线；超时=增强层
        # 降级同路径——保留原消息、WARN、返回空更新）。
        async with asyncio.timeout(30.0):
            response = await model.ainvoke(convo, config=config)
        content = getattr(response, "content", "")
        if isinstance(content, list):
            content = "".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict)
            )
        new_summary = str(content).strip()
        if not new_summary:
            raise ValueError("摘要模型返回空内容")
    except Exception as exc:  # noqa: BLE001 —— 增强层降级：不阻塞主链路（失败语义红测试锁死）
        AgentLog(
            message=(
                "短期记忆摘要失败（保留原消息继续本轮，不阻塞主链路）："
                f"error={type(exc).__name__}: {str(exc)[:200]}"
            ),
            graph="main",
            node="summarize",
        ).warning()
        return {}
    removals = plan_summarize_removals(messages, window_turns)
    return {"summary": new_summary, "messages": removals}
