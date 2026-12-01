"""引用忠实性判分（D6——恰 1 次 judge；悬空引用确定性核零 judge；A31 维度族）。

核对面：回答中的 `[n]` 锚点 vs 来源卡供给面——
- 悬空锚点（n 超出供给编号）→ failed 确定性收口（零 judge——[n]↔sources 双向
  一致性是 api.md 契约面，非语义判断）；
- 无锚点（recall/direct 免引用形态）→ not_applicable；
- 有效锚点 → 恰 1 次 judge 判每锚点与所引来源的相关支持性 → score=支持比 →
  classify(0.8) 收口。
"""

import re
from typing import Any

from pydantic import BaseModel, Field

from app.benchmarks.capture import JudgingInput
from app.benchmarks.pipeline import DimensionVerdict
from app.benchmarks.state_machine import (
    STATUS_FAILED,
    STATUS_NOT_APPLICABLE,
    classify,
)

#: A31 维度名
DIMENSION = "citations"

#: 阈值（与 D7 classify 缺省一致——显式命名便于维度族复核）
CITATION_THRESHOLD = 0.8

_ANCHOR_RE = re.compile(r"\[(\d{1,3})\]")


class AnchorVerdicts(BaseModel):
    """引用支持性 judge 输出：锚点编号 → 是否被所引来源支持。"""

    supported: dict[str, bool] = Field(description="锚点编号（字符串）→ 支持性")


async def judge_citation_faithfulness(
    judging_input: JudgingInput,
    *,
    judge_client: Any,
) -> DimensionVerdict:
    """引用忠实性判分：锚点抽取 → 悬空确定性核 → 恰 1 次 judge 支持性 → classify。"""
    answer_md = judging_input.answer_md
    if not answer_md or not answer_md.strip():
        return DimensionVerdict(dimension=DIMENSION, status=STATUS_NOT_APPLICABLE)

    anchors = sorted({int(match.group(1)) for match in _ANCHOR_RE.finditer(answer_md)})
    if not anchors:
        return DimensionVerdict(dimension=DIMENSION, status=STATUS_NOT_APPLICABLE)

    source_count = len(judging_input.sources)
    dangling = [n for n in anchors if n < 1 or n > source_count]
    if dangling:
        return DimensionVerdict(
            dimension=DIMENSION,
            status=STATUS_FAILED,
            score=0.0,
            meta={"dangling_anchors": dangling},
        )

    sources_brief = "\n".join(
        f"[{index + 1}] {entry.get('title') or ''} {entry.get('url') or ''}".strip()
        for index, entry in enumerate(judging_input.sources)
    )
    prompt = (
        "你是引用忠实性评估器。判断【回答】中的每个 [n] 引用锚点是否被对应来源"
        "（来源编号与锚点 n 对应）实质支持（来源内容能支撑该锚点所附着的陈述）。\n"
        "【来源列表】:\n" + sources_brief + "\n"
        "【回答】: " + answer_md[:2500] + "\n"
        f'输出 JSON：{{"supported": {{"<锚点编号>": true|false, ...}}}}——'
        f"须覆盖全部锚点 {anchors}。"
    )
    verdicts = await judge_client.judge_structured(prompt, AnchorVerdicts)
    supported_flags = [
        bool(verdicts.supported.get(str(anchor), False)) for anchor in anchors
    ]
    score = round(sum(1.0 for flag in supported_flags if flag) / len(supported_flags), 4)
    unsupported = [
        str(anchor) for anchor, flag in zip(anchors, supported_flags, strict=False) if not flag
    ]
    return DimensionVerdict(
        dimension=DIMENSION,
        status=classify(score, threshold=CITATION_THRESHOLD),
        score=score,
        meta={"unsupported_anchors": unsupported},
    )
