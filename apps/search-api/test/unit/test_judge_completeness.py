"""unit 层：completeness 判分（D7——恰 1 次 judge / prompt 独立自研 prompts/
completeness.md / 紧凑投影键恰集 / classify(0.8) 复用）。"""

import asyncio
import unicodedata
from dataclasses import asdict
from pathlib import Path

import pytest

from app.benchmarks.capture import build_compact_projection
from app.benchmarks.judges.completeness import (
    DIMENSION,
    PROMPT_PATH,
    judge_completeness,
)
from app.benchmarks.state_machine import STATUS_FAILED, STATUS_NOT_APPLICABLE, STATUS_PASSED

REPO_ROOT = Path(__file__).resolve().parents[4]
BASELINE_PROMPTS_ROOT = REPO_ROOT / "apps" / "search-api" / "app" / "agent" / "prompts"


class FakeJudge:
    def __init__(self, score: float):
        self.score = score
        self.calls = 0
        self.prompts: list[str] = []

    async def judge_structured(self, prompt, schema):
        self.calls += 1
        self.prompts.append(prompt)
        return schema(completeness=self.score, missing="")


def _projection(answer: str, query: str = "北京有哪些世界遗产？") -> object:
    capture = {
        "query": query,
        "answer_md": answer,
        "sources": [{"ref_no": 1, "title": "t", "url": "https://x", "source_type": "web"}],
        "fused": [{"snippet": "不应进投影"}],
    }
    return build_compact_projection(capture)


def test_projection_keys_exactly_three():
    """紧凑投影键恰集（OQ-39）：{query, answer_md, sources}——不含检索原文/轨迹。"""
    projection = _projection("答案")
    dumped = asdict(projection)
    assert set(dumped) == {"query", "answer_md", "sources"}
    assert "不应进投影" not in str(dumped)


def test_prompt_file_exists_and_self_developed():
    assert PROMPT_PATH.is_file(), "prompts/completeness.md 缺位"
    text = PROMPT_PATH.read_text(encoding="utf-8")
    assert "完整性" in text and "completeness" in text  # 自研标记面


def test_prompt_not_leaking_into_baseline_prompts():
    """不碰四套基线 prompt（A12 红线）：completeness.md 显著行不在 app/agent/prompts/**。"""
    text = PROMPT_PATH.read_text(encoding="utf-8")
    baseline_files = list(BASELINE_PROMPTS_ROOT.rglob("*"))
    baseline_texts = [
        p.read_text(encoding="utf-8", errors="replace")
        for p in baseline_files
        if p.is_file() and p.suffix in (".md", ".txt")
    ]
    assert baseline_texts, "基线 prompt 扫描面应非空"
    for line in text.splitlines():
        normalized = unicodedata.normalize("NFKC", line.strip())
        if len(normalized) >= 12:
            for baseline in baseline_texts:
                assert normalized not in unicodedata.normalize("NFKC", baseline), (
                    f"completeness.md 行泄漏进基线 prompt 面：{normalized[:36]}"
                )


def test_prompt_marker_in_judge_call():
    judge = FakeJudge(score=0.95)
    asyncio.run(judge_completeness(_projection("回答"), judge_client=judge))
    prompt = judge.prompts[0]
    marker = PROMPT_PATH.read_text(encoding="utf-8").strip().splitlines()[0]
    assert marker.strip() in prompt  # 自研 prompt 复刻进调用面


def test_high_score_passes_once():
    judge = FakeJudge(score=0.95)
    verdict = asyncio.run(judge_completeness(_projection("完整回答"), judge_client=judge))
    assert verdict.status == STATUS_PASSED
    assert judge.calls == 1  # 单条恰 1 次 judge


def test_low_score_fails():
    judge = FakeJudge(score=0.3)
    verdict = asyncio.run(judge_completeness(_projection("只答了一半"), judge_client=judge))
    assert verdict.status == STATUS_FAILED


def test_threshold_boundary_classify_reuse():
    judge_low = FakeJudge(score=0.79)
    judge_high = FakeJudge(score=0.80)
    assert (
        asyncio.run(judge_completeness(_projection("a"), judge_client=judge_low)).status
        == STATUS_FAILED
    )
    assert (
        asyncio.run(judge_completeness(_projection("a"), judge_client=judge_high)).status
        == STATUS_PASSED
    )  # 0.8 阈值 ≥ 语义（state_machine.classify 复用）


def test_empty_answer_not_applicable():
    judge = FakeJudge(score=1.0)
    verdict = asyncio.run(judge_completeness(_projection(""), judge_client=judge))
    assert verdict.status == STATUS_NOT_APPLICABLE
    assert judge.calls == 0


def test_dimension_name():
    assert DIMENSION == "completeness"


def test_expected_output_optional_enriches_prompt():
    judge = FakeJudge(score=0.9)
    asyncio.run(
        judge_completeness(
            _projection("回答"), judge_client=judge, expected_output="参考答案"
        )
    )
    assert "参考答案" in judge.prompts[0]
