"""ADR-M3 短期记忆纯函数 helper 单测：窗口装配 / 召回块 / 摘要触发规划。

契约锚：memory-data-model.md ADR-M3（messages(add_messages)+summary 键；
HumanMessage(query) 进入、AIMessage(answer_head ≤500) 沉淀；窗口 window_turns=3 +
max_tokens_before_summary=4000 触发 summarize；ADR-M3 口径修订 2026-12-06 用户裁决
（6→3，rewrite 提示词体积贴 num_ctx=8192 的降档）。
"""

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage

from app.agent.memory.short_memory import (
    ADR_M3_ANSWER_HEAD_CHARS,
    DEFAULT_MAX_SUMMARY_TOKENS,
    DEFAULT_MAX_TOKENS_BEFORE_SUMMARY,
    DEFAULT_WINDOW_TURNS,
    estimate_message_tokens,
    format_history_block,
    history_window_from_messages,
    plan_summarize_removals,
    recall_items_from_messages,
    should_summarize_messages,
    summary_context_block,
    window_turns_from_spec,
)


def _pair(question: str, answer: str) -> list:
    return [HumanMessage(question), AIMessage(answer)]


def test_config_key_checkpointer_literal_guard() -> None:
    """P3-b（批次 2b §11 清偿，R8/R16 同口径字面护栏）：CONFIG_KEY_CHECKPOINTER
    私有常量字面值护栏——langgraph 借出通道常量 `__pregel_checkpointer`（上游私有
    演进面：常量更名/搬迁即显式红，防静默漂移使 configurable 借出失效=跨轮记忆
    静默丢失）。"""
    from langgraph._internal._constants import CONFIG_KEY_CHECKPOINTER

    assert CONFIG_KEY_CHECKPOINTER == "__pregel_checkpointer"


class TestHistoryWindowFromMessages:
    def test_completed_pairs_only_newest_window(self) -> None:
        """只取「Human→AI」完整配对；截最近 window_turns 对；时间正序输出。"""
        messages = [
            *_pair("q0", "a0"),
            HumanMessage("孤儿问句（未答——failed 轮语义，不产条目）"),
            *_pair("q1", "a1"),
            *_pair("q2", "a2"),
            *_pair("q3", "a3"),
            *_pair("q4", "a4"),
            *_pair("q5", "a5"),
            *_pair("q6", "a6"),
        ]
        items = history_window_from_messages(messages, window_turns=6)
        assert [item["q"] for item in items] == ["q1", "q2", "q3", "q4", "q5", "q6"]

    def test_head_clipped_to_adr_m3_500(self) -> None:
        """答案头 ≤500 chars（ADR-M3 沉淀口径——挂账「fast 追问 200 字重定窗」的新窗）。"""
        messages = _pair("q", "长" * 900)
        items = history_window_from_messages(messages, window_turns=6)
        assert len(items[0]["a_head"]) == ADR_M3_ANSWER_HEAD_CHARS == 500

    def test_malformed_messages_tolerated(self) -> None:
        """非消息对象/空列表/None 全防御：空窗口不抛。"""
        assert history_window_from_messages(None, 6) == []
        assert history_window_from_messages([1, "x", None], 6) == []
        assert (
            history_window_from_messages(
                [AIMessage("先答后问不算配对"), HumanMessage("q")], 6
            )
            == []
        )

    def test_window_turns_floor(self) -> None:
        """非法窗口（0/负）回落至少 1。"""
        items = history_window_from_messages(_pair("q", "a"), window_turns=0)
        assert [item["q"] for item in items] == ["q"]


class TestFormatHistoryBlock:
    def test_qa_lines_shape_unchanged(self) -> None:
        """Q:/A: 两行逐轮（与既有 rewrite/planner 历史块同形——提示词形态迁移零漂移）。"""
        block = format_history_block([{"q": "上一问", "a_head": "上一答"}])
        assert block == "Q: 上一问\nA: 上一答"

    def test_empty_items_empty_string(self) -> None:
        assert format_history_block([]) == ""
        assert format_history_block(None) == ""


class TestRecallItems:
    def test_b12_entry_rule_over_messages_window(self) -> None:
        """B12 history_block 条目定界：条目=窗口内 (query, answer_head) 对经
        assemble_history_recall 配方（首段保结论 + 软顶 6000 溢出丢最旧）。"""
        messages = [
            *_pair("更早一问", "首段结论。\n\n## 节标题\n节首句。"),
            *_pair("最近一问", "近轮首段。"),
        ]
        items = recall_items_from_messages(messages, window_turns=6)
        assert [item["q"] for item in items] == ["更早一问", "最近一问"]
        assert items[-1]["a"].startswith("近轮首段")

    def test_empty_messages_empty(self) -> None:
        assert recall_items_from_messages([], 6) == []


class TestSummaryPlanning:
    def test_estimate_counts_message_contents(self) -> None:
        est = estimate_message_tokens([HumanMessage("ab"), AIMessage("cd")])
        assert est == 4

    def test_should_summarize_threshold(self) -> None:
        """消息估算 token > max_tokens_before_summary 才触发。"""
        messages = [*_pair("q", "a" * 100)]  # 估算 token = 1 + 100 = 101
        assert should_summarize_messages(messages, 101) is False  # 等于阈值不触发
        assert should_summarize_messages(messages, 100) is True

    def test_should_summarize_needs_min_pairs(self) -> None:
        """无完整配对（首问轮）不触发——零 LLM 开销。"""
        assert should_summarize_messages([HumanMessage("a" * 9999)], 10) is False

    def test_plan_removals_keep_recent_pairs(self) -> None:
        """RemoveMessage 只删窗口外旧消息（保留最近 window_turns 对）。"""
        messages = [
            HumanMessage("s", id="m-s"),  # 窗口外孤儿——删
            HumanMessage("q0", id="m-q0"),
            AIMessage("a0", id="m-a0"),
            HumanMessage("q1", id="m-q1"),
            AIMessage("a1", id="m-a1"),
            HumanMessage("q2", id="m-q2"),
            AIMessage("a2", id="m-a2"),
        ]
        removals = plan_summarize_removals(messages, window_turns=2)
        removed_ids = {r.id for r in removals}
        assert removals
        assert all(isinstance(r, RemoveMessage) for r in removals)
        assert {"m-s", "m-q0", "m-a0"} == removed_ids
        assert all(m.id not in removed_ids for m in messages[-4:])

    def test_plan_removals_skips_idless(self) -> None:
        """id 缺失（裸构造）消息防御跳过——无从定向删除不抛。"""
        messages = [*_pair("q0", "a0"), *_pair("q1", "a1"), *_pair("q2", "a2")]
        assert plan_summarize_removals(messages, window_turns=1) == []

    def test_plan_removals_preserves_tail_unpaired_current_turn(self) -> None:
        """P0 红测试（评审 1）：生产拓扑形态——summarize 主壳第一站时本轮
        HumanMessage 刚经图输入注入、必为尾部未配对消息；删除规划不得波及尾部
        未配对消息（当前轮问题必须存活，否则终态沉淀 AIMessage 成孤儿、下一轮
        窗口丢失最近问答对）。"""
        messages = [
            HumanMessage("s", id="m-s"),
            HumanMessage("q0", id="m-q0"),
            AIMessage("a0", id="m-a0"),
            HumanMessage("q1", id="m-q1"),
            AIMessage("a1", id="m-a1"),
            HumanMessage("q2", id="m-q2"),
            AIMessage("a2", id="m-a2"),
            HumanMessage("当前轮问题（尾部未配对）", id="m-cur"),
        ]
        removals = plan_summarize_removals(messages, window_turns=2)
        removed_ids = {r.id for r in removals}
        # 保留=最近 2 对（q1/a1/q2/a2）+ 尾部未配对当前轮消息
        assert "m-cur" not in removed_ids
        assert "m-q1" not in removed_ids and "m-a1" not in removed_ids
        assert "m-q2" not in removed_ids and "m-a2" not in removed_ids
        # 删除=保留窗口起点之前的全部旧消息
        assert removed_ids == {"m-s", "m-q0", "m-a0"}

    def test_plan_removals_preserves_multiple_tail_unpaired(self) -> None:
        """尾部未配对消息（本轮注入形态：最后一个 Human 后无 AI）一律存活；
        尾部连续 Human→AI 属完整配对（配对规则），按窗口正常保留。"""
        messages = [
            *_pair_ided("q0", "a0", "m-q0", "m-a0"),
            *_pair_ided("q1", "a1", "m-q1", "m-a1"),
            HumanMessage("本轮注入（尾部未配对）", id="m-t1"),
        ]
        removals = plan_summarize_removals(messages, window_turns=1)
        removed_ids = {r.id for r in removals}
        assert removed_ids == {"m-q0", "m-a0"}  # 窗口=最近 1 对(q1,a1)，删窗口前旧消息
        assert "m-t1" not in removed_ids


def _pair_ided(q: str, a: str, qid: str, aid: str) -> list:
    return [HumanMessage(q, id=qid), AIMessage(a, id=aid)]


class TestSpecParsing:
    def test_window_turns_from_spec(self) -> None:
        spec = {"memory": {"short_term": {"window_turns": 4}}}
        assert window_turns_from_spec(spec) == 4

    def test_window_turns_defaults_and_invalid(self) -> None:
        # ADR-M3 口径修订（2026-12-06 用户裁决）：缺省窗口 6→3
        assert window_turns_from_spec(None) == DEFAULT_WINDOW_TURNS == 3
        assert window_turns_from_spec({}) == 3
        assert (
            window_turns_from_spec({"memory": {"short_term": {"window_turns": -3}}})
            == 3
        )
        assert (
            window_turns_from_spec({"memory": {"short_term": {"window_turns": "x"}}})
            == 3
        )

    def test_default_thresholds_match_contract(self) -> None:
        """nacos-config.md §3 memory.short_term 缺省值逐字。"""
        assert DEFAULT_MAX_TOKENS_BEFORE_SUMMARY == 4000
        assert DEFAULT_MAX_SUMMARY_TOKENS == 400


class TestSummaryContextBlock:
    def test_labeled_line(self) -> None:
        block = summary_context_block("此前摘要内容")
        assert "此前摘要内容" in block
        assert "摘要" in block

    def test_empty_summary_empty_block(self) -> None:
        assert summary_context_block("") == ""
        assert summary_context_block(None) == ""
