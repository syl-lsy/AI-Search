"""unit 层：引用忠实性（1 judge）+ 答案忠实性（claim 分解 + 批量判决 = 2 judge）。

D6 次数表：citations=1 / faithfulness=2；悬空引用确定性核零 judge；fake 计数断言。
"""

import asyncio

from pydantic import BaseModel

from app.benchmarks.capture import JudgingInput
from app.benchmarks.judges.citations import DIMENSION as CITATIONS_DIM
from app.benchmarks.judges.citations import judge_citation_faithfulness
from app.benchmarks.judges.faithfulness import (
    DIMENSION as FAITH_DIM,
)
from app.benchmarks.judges.faithfulness import judge_answer_faithfulness
from app.benchmarks.state_machine import (
    STATUS_FAILED,
    STATUS_NOT_APPLICABLE,
    STATUS_PASSED,
)


class AnchorVerdicts(BaseModel):
    supported: dict[str, bool]


class Claims(BaseModel):
    claims: list[str]


class BatchVerdict(BaseModel):
    verdicts: list[bool]


class SeqFakeJudge:
    """按序弹出结构化结果的 fake client（计数 + prompt 留痕）。"""

    def __init__(self, results: list[BaseModel]):
        self._results = list(results)
        self.calls = 0
        self.prompts: list[str] = []

    async def judge_structured(self, prompt, schema):
        self.calls += 1
        self.prompts.append(prompt)
        return self._results.pop(0)


def _input(answer_md: str, *, sources: int = 2, context: bool = True) -> JudgingInput:
    return JudgingInput(
        item_ref="cite-test",
        query="问题",
        query_type=None,
        search_strategy=None,
        answer_md=answer_md,
        retrieval_context=[{"snippet": "检索正文片段"}] if context else [],
        sources=[{"ref_no": i + 1, "title": f"t{i}", "url": f"https://s/{i}"} for i in range(sources)],
        expected_output=None,
        expected_docs=[],
        instructions=None,
        trajectory=[],
    )


# ---- 引用忠实性（恰 1 judge；悬空引用确定性核零 judge）----


def test_citations_no_anchors_not_applicable():
    judge = SeqFakeJudge([])
    verdict = asyncio.run(
        judge_citation_faithfulness(_input("无引用锚点的回答"), judge_client=judge)
    )
    assert verdict.status == STATUS_NOT_APPLICABLE
    assert judge.calls == 0


def test_citations_dangling_anchor_failed_zero_judge():
    judge = SeqFakeJudge([])
    verdict = asyncio.run(
        judge_citation_faithfulness(_input("回答引用 [5]。", sources=2), judge_client=judge)
    )
    assert verdict.status == STATUS_FAILED  # 悬空引用（供给面无该编号）确定性收口
    assert judge.calls == 0


def test_citations_single_judge_supported_ratio():
    judge = SeqFakeJudge([AnchorVerdicts(supported={"1": True, "2": False})])
    verdict = asyncio.run(
        judge_citation_faithfulness(_input("回答含 [1] 与 [2]。", sources=2), judge_client=judge)
    )
    assert judge.calls == 1  # 引用忠实性恰 1 次 judge
    assert verdict.status == STATUS_FAILED  # 1/2=0.5 < 0.8
    assert verdict.score == 0.5


def test_citations_all_supported_passes():
    judge = SeqFakeJudge([AnchorVerdicts(supported={"1": True, "2": True})])
    verdict = asyncio.run(
        judge_citation_faithfulness(_input("回答含 [1] 与 [2]。", sources=2), judge_client=judge)
    )
    assert verdict.status == STATUS_PASSED


def test_citations_dimension_name():
    assert CITATIONS_DIM == "citations"


# ---- 答案忠实性（恰 2 judge：claim 分解 + 批量判决）----


def test_faithfulness_exactly_two_judge_calls():
    judge = SeqFakeJudge(
        [
            Claims(claims=["声明一", "声明二"]),
            BatchVerdict(verdicts=[True, True]),
        ]
    )
    verdict = asyncio.run(
        judge_answer_faithfulness(_input("含两个声明的回答。"), judge_client=judge)
    )
    assert judge.calls == 2  # claim 分解 1 + 批量判决 1
    assert verdict.status == STATUS_PASSED


def test_faithfulness_two_prompts_distinct():
    judge = SeqFakeJudge(
        [
            Claims(claims=["c1"]),
            BatchVerdict(verdicts=[True]),
        ]
    )
    asyncio.run(judge_answer_faithfulness(_input("回答。"), judge_client=judge))
    assert judge.prompts[0] != judge.prompts[1]  # 分解与判决是两次不同调用


def test_faithfulness_partial_support_fails():
    judge = SeqFakeJudge(
        [
            Claims(claims=["声明一", "声明二", "声明三"]),
            BatchVerdict(verdicts=[True, True, False]),
        ]
    )
    verdict = asyncio.run(
        judge_answer_faithfulness(_input("三个声明的回答。"), judge_client=judge)
    )
    assert verdict.status == STATUS_FAILED  # 2/3≈0.67 < 0.8
    assert verdict.score == round(2 / 3, 4)


def test_faithfulness_unsupported_claims_in_meta():
    judge = SeqFakeJudge(
        [
            Claims(claims=["真声明", "假声明"]),
            BatchVerdict(verdicts=[True, False]),
        ]
    )
    verdict = asyncio.run(
        judge_answer_faithfulness(_input("回答。"), judge_client=judge)
    )
    assert verdict.meta.get("unsupported_claims") == ["假声明"]


def test_faithfulness_empty_answer_not_applicable():
    judge = SeqFakeJudge([])
    verdict = asyncio.run(judge_answer_faithfulness(_input(""), judge_client=judge))
    assert verdict.status == STATUS_NOT_APPLICABLE
    assert judge.calls == 0


def test_faithfulness_dimension_name():
    assert FAITH_DIM == "faithfulness"
