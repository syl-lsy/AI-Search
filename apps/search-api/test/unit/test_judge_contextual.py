"""unit 层：检索信噪比判分（D6/D7——集合运算打底零 LLM 先筛 + judge 精判残余；
不要求 expected_output；缺 expected_docs → not_applicable）。"""

import asyncio

from pydantic import BaseModel

from app.benchmarks.capture import JudgingInput
from app.benchmarks.judges.contextual import (
    DIMENSION,
    judge_contextual_relevancy,
)
from app.benchmarks.state_machine import (
    STATUS_FAILED,
    STATUS_NOT_APPLICABLE,
    STATUS_PASSED,
)


class ExtraRelevance(BaseModel):
    relevant: dict[str, bool]


class FakeJudge:
    def __init__(self, relevant: dict[str, bool]):
        self.relevant = relevant
        self.calls = 0
        self.prompts: list[str] = []

    async def judge_structured(self, prompt, schema):
        self.calls += 1
        self.prompts.append(prompt)
        return ExtraRelevance(relevant=self.relevant)


def _input(
    retrieved_urls: list[str],
    *,
    expected_urls: list[str] | None,
    kb_doc_id: str | None = None,
) -> JudgingInput:
    context = [
        {"url": url, "snippet": f"片段 {url}", "kb_doc_id": kb_doc_id} for url in retrieved_urls
    ]
    expected = [{"url": url} for url in (expected_urls or [])]
    return JudgingInput(
        item_ref="ctx-test",
        query="问题",
        query_type=None,
        search_strategy=None,
        answer_md="回答",
        retrieval_context=context,
        sources=[],
        expected_output=None,  # 不要求 expected_output（D6）
        expected_docs=expected,
        instructions=None,
        trajectory=[],
    )


def test_dimension_name():
    assert DIMENSION == "contextual"


def test_no_expected_output_required():
    """不要求 expected_output：判分只消费 expected_docs + retrieval_context。"""
    judge = FakeJudge({})
    verdict = asyncio.run(
        judge_contextual_relevancy(
            _input(["https://a"], expected_urls=["https://a"]), judge_client=judge
        )
    )
    assert verdict.status == STATUS_PASSED
    assert judge.calls == 0  # 无残余零 judge


def test_missing_expected_docs_not_applicable():
    judge = FakeJudge({})
    verdict = asyncio.run(
        judge_contextual_relevancy(
            _input(["https://whatever"], expected_urls=None), judge_client=judge
        )
    )
    assert verdict.status == STATUS_NOT_APPLICABLE  # 开放网络子集缺 expected_docs
    assert judge.calls == 0


def test_all_hit_no_extra_full_score_zero_judge():
    judge = FakeJudge({})
    verdict = asyncio.run(
        judge_contextual_relevancy(
            _input(["https://a/x", "https://b/y"], expected_urls=["https://a/x", "https://b/y"]),
            judge_client=judge,
        )
    )
    assert verdict.status == STATUS_PASSED
    assert verdict.score == 1.0
    assert judge.calls == 0  # 残余空 → judge 不触发


def test_partial_hit_recall_penalty():
    judge = FakeJudge({})
    verdict = asyncio.run(
        judge_contextual_relevancy(
            _input(["https://a/x"], expected_urls=["https://a/x", "https://b/y"]),
            judge_client=judge,
        )
    )
    assert verdict.status == STATUS_FAILED
    assert verdict.score == 0.5  # 1/2（漏检进分母）
    assert judge.calls == 0  # 无多余来源 → 残余空零 judge


def test_extra_noise_judged_irrelevant_penalizes_once():
    judge = FakeJudge({"https://noise": False})
    verdict = asyncio.run(
        judge_contextual_relevancy(
            _input(
                ["https://a/x", "https://b/y", "https://noise"],
                expected_urls=["https://a/x", "https://b/y"],
            ),
            judge_client=judge,
        )
    )
    assert judge.calls == 1  # 残余恰 1 次 judge
    assert verdict.score == round(2 / 3, 4)  # 2/(2+1 噪声)
    assert verdict.status == STATUS_FAILED


def test_extra_judged_relevant_not_penalized():
    judge = FakeJudge({"url:extra/": True})  # 归一键形态（setops 契约，test_sets 锁定）
    verdict = asyncio.run(
        judge_contextual_relevancy(
            _input(
                ["https://a/x", "https://b/y", "https://extra"],
                expected_urls=["https://a/x", "https://b/y"],
            ),
            judge_client=judge,
        )
    )
    assert verdict.status == STATUS_PASSED
    assert verdict.score == 1.0  # extra 判相关 → 不进噪声分母


def test_nothing_retrieved_zero_score():
    judge = FakeJudge({})
    verdict = asyncio.run(
        judge_contextual_relevancy(
            _input([], expected_urls=["https://a/x"]), judge_client=judge
        )
    )
    assert verdict.status == STATUS_FAILED
    assert verdict.score == 0.0
