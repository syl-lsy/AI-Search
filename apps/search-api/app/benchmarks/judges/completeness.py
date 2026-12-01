"""completeness 判分（D7——恰 1 次 judge；prompt 独立自研 prompts/completeness.md；
输入=紧凑投影（OQ-39：仅 query + answer_md + sources——不含检索原文/轨迹）；
分数经 state_machine.classify(0.8) 收口——A12 四套基线 prompt 面零触碰）。"""

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.benchmarks.capture import CompactProjection
from app.benchmarks.pipeline import DimensionVerdict
from app.benchmarks.state_machine import STATUS_NOT_APPLICABLE, classify

#: A31 维度名
DIMENSION = "completeness"

#: 自研 prompt（A31 判分资产入 git；与四套基线 prompt 面零交集——测试锁死）
PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "completeness.md"

#: completeness 阈值（D7 classify 缺省口径）
COMPLETENESS_THRESHOLD = 0.8


class CompletenessJudgement(BaseModel):
    """completeness judge 结构化输出（0.0~1.0 覆盖度 + 遗漏摘要）。"""

    completeness: float = Field(ge=0.0, le=1.0)
    missing: str = ""


def _load_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


async def judge_completeness(
    projection: CompactProjection,
    *,
    judge_client: Any,
    expected_output: str | None = None,
) -> DimensionVerdict:
    """completeness 判分：紧凑投影 + judge 恰 1 次 → classify(0.8) 收口。"""
    answer_md = projection.answer_md
    if not answer_md or not answer_md.strip():
        return DimensionVerdict(dimension=DIMENSION, status=STATUS_NOT_APPLICABLE)

    expected_section = (
        f"\n【参考答案】: {expected_output[:1500]}" if expected_output else ""
    )
    prompt = (
        _load_prompt().strip()
        + "\n\n---\n请按上述评分标准判分。\n"
        + "【问题】: "
        + projection.query
        + expected_section
        + "\n【回答】: "
        + answer_md[:3000]
        + "\n"
        + '输出严格 JSON：{"completeness": <0.0~1.0>, "missing": "<遗漏摘要>"}'
    )
    judgement = await judge_client.judge_structured(prompt, CompletenessJudgement)
    status = classify(judgement.completeness, threshold=COMPLETENESS_THRESHOLD)
    return DimensionVerdict(
        dimension=DIMENSION,
        status=status,
        score=round(judgement.completeness, 4),
        meta={"missing": judgement.missing[:300], "prompt_version": "completeness-v1"},
    )
