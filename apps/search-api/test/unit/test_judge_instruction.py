"""unit 层：指令遵循判分（D6——确定性核 ≤3000 字读 config_center defaults 禁硬编码 /
引用格式核 / direct 轮零 judge / 篇幅软引导恰 1 次 judge）。"""

import asyncio

from app.benchmarks.capture import JudgingInput
from app.benchmarks.judges.instruction import (
    DIMENSION,
    judge_instruction_following,
    max_answer_chars,
)
from app.benchmarks.state_machine import (
    STATUS_FAILED,
    STATUS_NOT_APPLICABLE,
    STATUS_PASSED,
)
from app.config_center import defaults as defaults_module

try:
    from app.config_center.defaults import SPEC_CONFIG
except ImportError:  # pragma: no cover —— SPEC_CONFIG 恒在（defaults.py:147）
    SPEC_CONFIG = {}


class FakeJudge:
    def __init__(self, appropriate: bool):
        self.appropriate = appropriate
        self.calls = 0
        self.prompts: list[str] = []

    async def judge_structured(self, prompt, schema):
        self.calls += 1
        self.prompts.append(prompt)
        return schema(appropriate=self.appropriate, reason="")


def _input(
    answer_md: str,
    *,
    source_count: int = 2,
    query: str = "问题",
) -> JudgingInput:
    return JudgingInput(
        item_ref="instr-test",
        query=query,
        query_type=None,
        search_strategy=None,
        answer_md=answer_md,
        retrieval_context=[],
        sources=[{"ref_no": i + 1} for i in range(source_count)],
        expected_output=None,
        expected_docs=[],
        instructions=None,
        trajectory=[],
    )


def test_dimension_name():
    assert DIMENSION == "instruction"


def test_max_chars_read_from_defaults_not_hardcoded():
    """3000 上限来自 SPEC_CONFIG defaults 面（禁硬编码——monkeypatch 翻转即变）。"""
    assert max_answer_chars(None) == SPEC_CONFIG["fast"]["max_answer_chars"]
    original = dict(SPEC_CONFIG["fast"])
    try:
        SPEC_CONFIG["fast"]["max_answer_chars"] = 50
        assert max_answer_chars(None) == 50
    finally:
        SPEC_CONFIG["fast"].clear()
        SPEC_CONFIG["fast"].update(original)


def test_over_length_fails_zero_judge(monkeypatch):
    """超长答案 → failed 且零 judge——上限值随 defaults 翻转（禁硬编码的行为面证明）。"""
    monkeypatch.setitem(SPEC_CONFIG["fast"], "max_answer_chars", 50)
    judge = FakeJudge(appropriate=True)
    verdict = asyncio.run(
        judge_instruction_following(
            _input("字" * 80), judge_client=judge, search_strategy="web"
        )
    )
    assert verdict.status == STATUS_FAILED
    assert judge.calls == 0  # 确定性核短路


def test_malformed_citation_fails_zero_judge():
    judge = FakeJudge(appropriate=True)
    verdict = asyncio.run(
        judge_instruction_following(
            _input("答案引用了不存在的来源 [9]。", source_count=2),
            judge_client=judge,
            search_strategy="web",
        )
    )
    assert verdict.status == STATUS_FAILED
    assert judge.calls == 0


def test_malformed_bracket_fails_zero_judge():
    judge = FakeJudge(appropriate=True)
    verdict = asyncio.run(
        judge_instruction_following(
            _input("答案带空引用括号 [] 与字母括号 [abc]。", source_count=2),
            judge_client=judge,
            search_strategy="web",
        )
    )
    assert verdict.status == STATUS_FAILED
    assert judge.calls == 0


def test_valid_direct_round_passes_zero_judge():
    """direct 轮只核确定性项：确定性通过即 passed，篇幅软引导 judge 零调用。"""
    judge = FakeJudge(appropriate=False)  # 若被调用即翻 fail——期望零调用
    verdict = asyncio.run(
        judge_instruction_following(
            _input("这是直接回答：42。", source_count=2),
            judge_client=judge,
            search_strategy="direct",
        )
    )
    assert verdict.status == STATUS_PASSED
    assert judge.calls == 0


def test_valid_non_direct_runs_soft_guidance_once():
    judge = FakeJudge(appropriate=True)
    verdict = asyncio.run(
        judge_instruction_following(
            _input("这是一条带 [1] 引用的正常长度回答。", source_count=2),
            judge_client=judge,
            search_strategy="web",
        )
    )
    assert verdict.status == STATUS_PASSED
    assert judge.calls == 1  # 篇幅软引导恰 1 次 judge


def test_soft_guidance_judge_failure_marks_failed():
    judge = FakeJudge(appropriate=False)
    verdict = asyncio.run(
        judge_instruction_following(
            _input("这是一条带 [1] 引用的正常长度回答。", source_count=2),
            judge_client=judge,
            search_strategy="web",
        )
    )
    assert verdict.status == STATUS_FAILED


def test_empty_answer_not_applicable():
    judge = FakeJudge(appropriate=True)
    verdict = asyncio.run(
        judge_instruction_following(_input(""), judge_client=judge, search_strategy="web")
    )
    assert verdict.status == STATUS_NOT_APPLICABLE
