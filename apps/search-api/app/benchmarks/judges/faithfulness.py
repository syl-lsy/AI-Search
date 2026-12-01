"""答案忠实性判分（D6——恰 2 次 judge：claim 分解 + 批量判决；supported 比例 →
classify(0.8)；无检索面轮 → not_applicable——零内容忠实性无判据）。"""

from typing import Any

from pydantic import BaseModel, Field

from app.benchmarks.capture import JudgingInput
from app.benchmarks.pipeline import DimensionVerdict
from app.benchmarks.state_machine import (
    STATUS_NOT_APPLICABLE,
    classify,
)

#: A31 维度名
DIMENSION = "faithfulness"

#: 阈值（D7 classify 缺省口径）
FAITHFULNESS_THRESHOLD = 0.8


class Claims(BaseModel):
    """claim 分解 judge 输出（第一次调用）。"""

    claims: list[str] = Field(description="回答的事实性声明逐条分解")


class BatchVerdict(BaseModel):
    """批量判决 judge 输出（第二次调用）：与 claims 一一对应的支持性。"""

    verdicts: list[bool] = Field(description="与 claims 等长的支持性布尔表")


async def judge_answer_faithfulness(
    judging_input: JudgingInput,
    *,
    judge_client: Any,
) -> DimensionVerdict:
    """答案忠实性：恰 2 次 judge（分解+判决）→ supported 比 → classify(0.8)。"""
    answer_md = judging_input.answer_md
    if not answer_md or not answer_md.strip():
        return DimensionVerdict(dimension=DIMENSION, status=STATUS_NOT_APPLICABLE)
    if not judging_input.retrieval_context and not judging_input.sources:
        return DimensionVerdict(dimension=DIMENSION, status=STATUS_NOT_APPLICABLE)

    context_text = "\n".join(
        str(entry.get("snippet") or "")[:400]
        for entry in judging_input.retrieval_context
        if isinstance(entry, dict)
    )[:2500]

    # ── 调用 1：claim 分解 ──
    decompose_prompt = (
        "你是声明分解器。把【回答】分解为逐条可核查的事实性声明（不合并、不遗漏、"
        "每条单一断言）。\n【回答】: " + answer_md[:2500] + "\n"
        '输出 JSON：{"claims": ["声明一", "声明二", ...]}'
    )
    claims_model = await judge_client.judge_structured(decompose_prompt, Claims)
    claims = [claim for claim in claims_model.claims if claim.strip()]
    if not claims:
        return DimensionVerdict(
            dimension=DIMENSION, status=STATUS_NOT_APPLICABLE, meta={"claims": 0}
        )

    # ── 调用 2：批量判决（claims vs 检索面）──
    verdict_prompt = (
        "你是忠实性判决器。逐条判断【声明】是否被【检索面】实质支持（无检索面佐证的"
        "外部断言判 false）。\n【检索面】: " + (context_text or "（无）") + "\n"
        + "【声明列表】:\n"
        + "\n".join(f"{index + 1}. {claim}" for index, claim in enumerate(claims))
        + "\n"
        + f'输出 JSON：{{"verdicts": [true|false, ...]}}——与声明列表等长（{len(claims)} 项）。'
    )
    batch = await judge_client.judge_structured(verdict_prompt, BatchVerdict)
    verdicts = list(batch.verdicts)[: len(claims)]
    while len(verdicts) < len(claims):
        verdicts.append(False)  # 缺项保守判 false（忠实性宁严勿宽）

    supported = sum(1 for flag in verdicts if flag)
    score = round(supported / len(claims), 4)
    unsupported_claims = [
        claim for claim, flag in zip(claims, verdicts, strict=False) if not flag
    ]
    return DimensionVerdict(
        dimension=DIMENSION,
        status=classify(score, threshold=FAITHFULNESS_THRESHOLD),
        score=score,
        meta={"claims": len(claims), "unsupported_claims": unsupported_claims[:5]},
    )
