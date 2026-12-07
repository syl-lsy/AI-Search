"""ADR-M3 短期记忆纯函数 helper（图侧消费窗——rewrite/planner/synthesis/summarize 共用）。

契约锚：memory-data-model.md ADR-M3（checkpointer 管理短期记忆；messages(add_messages)
+ summary 键；每轮 HumanMessage(query) 进入、终态 AIMessage(answer_head ≤500 chars)
沉淀；rewrite/planner 的模型输入经窗口过滤 = 窗口（window_turns=3）+ running summary，
消息估算超 max_tokens_before_summary(4000) 触发 summarize 节点）。参数源 = Agent Spec
`memory.short_term`（nacos-config.md §3，取代弃用迁移的 `history` 节）。

挂账顺路（m5-m6-initiation §7）：fast 追问 200 字重定窗——旧窗 `history.answer_head_chars=200`
（SQL SUBSTRING 装配，已随 ADR-M3 history 注入下线而废除）→ 新窗=ADR-M3 沉淀口径
`AIMessage(answer_head ≤500)`（本模块 `ADR_M3_ANSWER_HEAD_CHARS=500` 钉 ADR-M3 决策行文字；
memory.short_term 无独立键位——500 是契约明文，非可调参数）。
B12 history_block 条目定界：recall 变体注入块条目 = messages 窗内最近 ≤window_turns 轮的
(query, answer_head) 对，经 `assemble_history_recall` 既有配方（首段保结论/骨架、近轮放宽、
总软顶 6000 字符溢出丢最旧、空答案轮跳过）成形（ADR-M3 许可的历史原料形态差——骨架配方的
原料从 answer_md 全文变为 ≤500 沉淀头）。

纯函数边界：零 IO / 零 LLM / 零全局态（消息对象只读）。LLM 调用归 summarize 节点
（nodes/summarize.py），本模块只做触发判定（`should_summarize_messages`）与删除规划
（`plan_summarize_removals` → RemoveMessage 列表）。
"""

from collections.abc import Mapping
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, RemoveMessage

from app.utils.history_recall import assemble_history_recall, render_history_recall

__all__ = [
    "ADR_M3_ANSWER_HEAD_CHARS",
    "DEFAULT_MAX_SUMMARY_TOKENS",
    "DEFAULT_MAX_TOKENS_BEFORE_SUMMARY",
    "DEFAULT_WINDOW_TURNS",
    "SUMMARY_BLOCK_HEADER",
    "estimate_message_tokens",
    "format_history_block",
    "history_window_from_messages",
    "plan_summarize_removals",
    "recall_block_from_messages",
    "recall_items_from_messages",
    "should_summarize_messages",
    "short_term_params",
    "summary_context_block",
    "window_turns_from_spec",
]

#: ADR-M3 沉淀口径：终态 AIMessage(answer_head ≤500 chars)——重定窗后的新历史答案头。
ADR_M3_ANSWER_HEAD_CHARS = 500

#: spec.memory.short_term 缺省值（nacos-config.md §3 逐字；非法/缺失回落）。
#: window_turns：ADR-M3 口径修订（2026-12-06 用户裁决）6→3——批次 2a 历史窗
#: 「每对=问题全文+沉淀头 ≤500」后提示词体积贴 num_ctx=8192，窗口对数为主杠杆。
DEFAULT_WINDOW_TURNS = 3
DEFAULT_MAX_TOKENS_BEFORE_SUMMARY = 4000
DEFAULT_MAX_SUMMARY_TOKENS = 400

#: running summary 注入块的标签行（rewrite/planner/synthesis 共用形态）。
SUMMARY_BLOCK_HEADER = "（此前对话摘要——更早轮次已压缩）"


def short_term_params(spec: Any) -> dict[str, Any]:
    """spec.memory.short_term 节（OQ-11 轮内快照同源；非 Mapping 回落空 dict）。"""
    memory = spec.get("memory") if isinstance(spec, Mapping) else None
    section = memory.get("short_term") if isinstance(memory, Mapping) else None
    return dict(section) if isinstance(section, Mapping) else {}


def window_turns_from_spec(spec: Any) -> int:
    """`memory.short_term.window_turns`（缺失/非法/越界回落 DEFAULT_WINDOW_TURNS=3；下限 1）。"""
    try:
        value = int(short_term_params(spec).get("window_turns", DEFAULT_WINDOW_TURNS))
        if value >= 1:
            return value
    except (TypeError, ValueError):
        pass
    return DEFAULT_WINDOW_TURNS


def max_tokens_before_summary(spec: Any) -> int:
    """`memory.short_term.max_tokens_before_summary`（缺失/非法回落 4000；下限 1）。"""
    try:
        value = int(
            short_term_params(spec).get(
                "max_tokens_before_summary", DEFAULT_MAX_TOKENS_BEFORE_SUMMARY
            )
        )
        if value >= 1:
            return value
    except (TypeError, ValueError):
        pass
    return DEFAULT_MAX_TOKENS_BEFORE_SUMMARY


def max_summary_tokens(spec: Any) -> int:
    """`memory.short_term.max_summary_tokens`（缺失/非法回落 400；下限 1）。"""
    try:
        value = int(
            short_term_params(spec).get(
                "max_summary_tokens", DEFAULT_MAX_SUMMARY_TOKENS
            )
        )
        if value >= 1:
            return value
    except (TypeError, ValueError):
        pass
    return DEFAULT_MAX_SUMMARY_TOKENS


def _content_text(message: Any) -> str:
    """消息文本内容（str 直取；list-of-blocks 拼文本块；其余空串）。"""
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, Mapping)
        )
    return ""


def _is_ai(message: Any) -> bool:
    return isinstance(message, AIMessage)


def _is_human(message: Any) -> bool:
    return isinstance(message, HumanMessage)


def _completed_pairs(messages: Any) -> list[tuple[BaseMessage, BaseMessage]]:
    """「HumanMessage → 紧随 AIMessage」完整配对（时间正序）。

    无答案轮（failed 语义——ADR-M3 沉淀只在有答案终态）不产条目：孤儿 HumanMessage
    跳过；AIMessage 先行无前置问句同样跳过。畸形条目（None/str）防御跳过。
    """
    if not isinstance(messages, (list, tuple)):
        return []
    pairs: list[tuple[BaseMessage, BaseMessage]] = []
    for index, message in enumerate(messages):
        if not _is_human(message):
            continue
        nxt = messages[index + 1] if index + 1 < len(messages) else None
        if nxt is not None and _is_ai(nxt):
            pairs.append((message, nxt))
    return pairs


def history_window_from_messages(
    messages: Any, window_turns: int = DEFAULT_WINDOW_TURNS
) -> list[dict[str, str]]:
    """messages 通道 → 指代消解窗口条目（{q, a_head≤500} 时间正序，最近 window_turns 对）。

    消费面 = fast.rewrite / deep.planner 的 `{{history}}` 提示词变量与 decision 判定
    语境（build_state_text 输入同形）——ADR-M3 §6.5 通道一迁移：原料从 TurnRunner SQL
    行集（a_head≤200）改为 checkpointer messages 沉淀头（≤500）。
    """
    pairs = _completed_pairs(messages)
    try:
        turns = int(window_turns)
    except (TypeError, ValueError):
        turns = DEFAULT_WINDOW_TURNS
    turns = max(1, turns)
    windowed = pairs[-turns:]
    return [
        {
            "q": _content_text(question),
            "a_head": _content_text(answer)[:ADR_M3_ANSWER_HEAD_CHARS],
        }
        for question, answer in windowed
    ]


def format_history_block(items: Any) -> str:
    """窗口条目 → Q:/A: 逐轮文本块（空装配空串——与既有 rewrite/planner 块同形）。"""
    if not isinstance(items, (list, tuple)):
        return ""
    lines = [
        f"Q: {item.get('q', '')}\nA: {item.get('a_head', '')}"
        for item in items
        if isinstance(item, Mapping)
    ]
    return "\n".join(lines)


def recall_items_from_messages(
    messages: Any, window_turns: int = DEFAULT_WINDOW_TURNS
) -> list[dict[str, str]]:
    """B12 recall 变体注入块条目定界（§7 挂账顺路）：窗口对 → assemble_history_recall
    既有配方（骨架/软顶/丢最旧条目规则不变，原料=≤500 沉淀头）。"""
    pairs = _completed_pairs(messages)
    try:
        turns = int(window_turns)
    except (TypeError, ValueError):
        turns = DEFAULT_WINDOW_TURNS
    turns = max(1, turns)
    windowed = pairs[-turns:]
    return assemble_history_recall(
        [(_content_text(question), _content_text(answer)) for question, answer in windowed]
    )


def recall_block_from_messages(
    messages: Any, window_turns: int = DEFAULT_WINDOW_TURNS
) -> str:
    """recall 变体 `{{history_block}}` 文本块（Q:/A: 渲染——render_history_recall 同形）。"""
    return render_history_recall(recall_items_from_messages(messages, window_turns=window_turns))


def estimate_message_tokens(messages: Any) -> int:
    """消息序列 token 估算（确定性启发式，零 tokenizer 依赖）。

    口径：字符数 1:1（中文主语境的保守上界——中文 ≈1~1.5 char/token，英文 ≈4；
    取 1:1 偏保守=提前触发摘要，宁可早 compress 不可超窗）。畸形条目按 0 计。
    """
    if not isinstance(messages, (list, tuple)):
        return 0
    return sum(len(_content_text(message)) for message in messages)


def should_summarize_messages(messages: Any, threshold_tokens: int) -> bool:
    """摘要触发判定（ADR-M3：消息估算超 max_tokens_before_summary 触发 summarize）。

    两重门：①估算 token > threshold（等值不触发）；②存在 ≥1 完整 (问,答) 对——
    首问轮（单 HumanMessage 未沉淀）零触发，杜绝每轮多余 LLM 调用。
    """
    if not _completed_pairs(messages):
        return False
    return estimate_message_tokens(messages) > threshold_tokens


def plan_summarize_removals(
    messages: Any, window_turns: int = DEFAULT_WINDOW_TURNS
) -> list[RemoveMessage]:
    """摘要后旧消息删除规划：RemoveMessage 只删「最近 window_turns 对首条之前」的
    旧消息（ADR-M3「旧消息 RemoveMessage 只留摘要与最近消息」）；序列短于窗口 →
    空规划。

    **保留集=最近 window_turns 对 + 其后全部消息（含尾部未配对消息）**——生产拓扑
    下 summarize 是主壳第一站，本轮 HumanMessage 刚经图输入注入、必为尾部未配对
    消息：若按「完整配对」收敛保留集会把当前轮问题从 checkpointer 删除（终态沉淀
    AIMessage 成孤儿、下一轮窗口丢失最近问答对——评审 P0 修复）。

    id 缺失的消息跳过（无 id 无从定向删除——图内 state 消息经 add_messages reducer
    均已携带 id；裸构造消息 id=None 属测试/边界形态，防御跳过不抛）。"""
    if not isinstance(messages, (list, tuple)):
        return []
    try:
        turns = int(window_turns)
    except (TypeError, ValueError):
        turns = DEFAULT_WINDOW_TURNS
    turns = max(1, turns)
    pairs = _completed_pairs(messages)
    if len(pairs) <= turns:
        return []
    first_keep = pairs[-turns][0]
    first_keep_index: int | None = None
    for index, message in enumerate(messages):
        if message is first_keep:
            first_keep_index = index
            break
    if first_keep_index is None:
        return []
    removals: list[RemoveMessage] = []
    for message in messages[:first_keep_index]:
        message_id = getattr(message, "id", None)
        if isinstance(message_id, str) and message_id:
            removals.append(RemoveMessage(id=message_id))
    return removals


def summary_context_block(summary: Any) -> str:
    """running summary → 注入块（空摘要空串；标签行防模型把摘要误读为当前问句）。"""
    text = str(summary or "").strip()
    if not text:
        return ""
    return f"{SUMMARY_BLOCK_HEADER}\n{text}"
