"""指令遵循判分（D6——确定性核 + 1 次 judge 软引导核；direct 轮只核确定性项）。

确定性核（零 judge）：
- **答案长度 ≤ max_answer_chars**：上限值读 config_center defaults
  `SPEC_CONFIG["fast"]["max_answer_chars"]`（§4.1「读 spec 值禁硬编码」——轮内
  spec 快照优先，缺省回落 SPEC_CONFIG）；
- **引用格式核**：`[n]` 锚点必须为纯数字且 n ∈ [1, len(sources)]（[n]↔sources
  一致性，api.md 口径）；空括号/字母括号/越界一律 violation。

软引导核（恰 1 次 judge，非 direct 轮且确定性通过才触发）：题型篇幅软引导——
judge 返回 appropriate（篇幅与结构是否契合问题类型，软引导非硬门）。
direct 轮（免检索直达）：零 judge，确定性通过即 passed。
空回答 → not_applicable。
"""

import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field

from app.benchmarks.capture import JudgingInput
from app.benchmarks.pipeline import DimensionVerdict
from app.benchmarks.state_machine import (
    STATUS_FAILED,
    STATUS_NOT_APPLICABLE,
    STATUS_PASSED,
)
from app.config_center.defaults import SPEC_CONFIG

#: A31 维度名
DIMENSION = "instruction"

#: 引用锚点形态（[纯数字]；空括号/字母括号为 violation）
_CITE_ANCHOR_RE = re.compile(r"\[(\d{1,3})\]")
_BAD_BRACKET_RE = re.compile(r"\[\s*\]|\[[^\]\d\s][^\]]*\]")


class GuidanceJudgement(BaseModel):
    """篇幅软引导 judge 结构化输出（软引导非硬门——只核契合性）。"""

    appropriate: bool = Field(description="篇幅与结构是否契合该问题类型（软引导）")
    reason: str = ""


def max_answer_chars(spec_section: Mapping[str, Any] | None) -> int:
    """答案硬上限（轮内 spec 快照 fast 节优先 → SPEC_CONFIG defaults 回落——单值来源
    config_center，禁硬编码）。"""
    if isinstance(spec_section, Mapping) and spec_section.get("max_answer_chars"):
        return int(spec_section["max_answer_chars"])
    fast_section = SPEC_CONFIG.get("fast")
    value = fast_section.get("max_answer_chars") if isinstance(fast_section, Mapping) else None
    return int(value) if value else 3000  # 3000 仅为 defaults 缺失时的防御兜底


def _citation_violation(answer_md: str, source_count: int) -> bool:
    """引用格式核：字母/空括号存在，或数字锚点越界（n<1 或 n>source_count）。"""
    if _BAD_BRACKET_RE.search(answer_md):
        return True
    for match in _CITE_ANCHOR_RE.finditer(answer_md):
        ref_no = int(match.group(1))
        if ref_no < 1 or ref_no > source_count:
            return True
    return False


async def judge_instruction_following(
    judging_input: JudgingInput,
    *,
    judge_client: Any,
    search_strategy: str | None = None,
    spec_section: Mapping[str, Any] | None = None,
) -> DimensionVerdict:
    """指令遵循判分：确定性核（长度+引用格式）→ direct 零 judge 收口 → 软引导 1 judge。"""
    answer_md = judging_input.answer_md
    if not answer_md or not answer_md.strip():
        return DimensionVerdict(dimension=DIMENSION, status=STATUS_NOT_APPLICABLE)

    # ── 确定性核（零 judge）──
    limit = max_answer_chars(spec_section)
    if len(answer_md) > limit:
        return DimensionVerdict(
            dimension=DIMENSION,
            status=STATUS_FAILED,
            score=0.0,
            meta={"violation": "over_length", "limit": limit, "actual": len(answer_md)},
        )
    if _citation_violation(answer_md, len(judging_input.sources)):
        return DimensionVerdict(
            dimension=DIMENSION, status=STATUS_FAILED, score=0.0, meta={"violation": "citation_format"}
        )

    # ── direct 轮：只核确定性项 + 语言跟随（语言面归探针族——此处确定性通过即收口）──
    if search_strategy == "direct":
        return DimensionVerdict(dimension=DIMENSION, status=STATUS_PASSED, score=1.0)

    # ── 软引导核（恰 1 次 judge）──
    prompt = (
        "你是指令遵循评估器。判断【回答】的篇幅与结构是否契合【问题】的类型软引导"
        "（事实题宜简短、多面题宜分节、对比题宜并列——软引导非硬门，明显失配才判不契合）。\n"
        "【问题】: " + judging_input.query + "\n"
        "【回答】: " + answer_md[:3000] + "\n"
        '输出 {"appropriate": bool, "reason": str}。'
    )
    judgement = await judge_client.judge_structured(prompt, GuidanceJudgement)
    return DimensionVerdict(
        dimension=DIMENSION,
        status=STATUS_PASSED if judgement.appropriate else STATUS_FAILED,
        score=1.0 if judgement.appropriate else 0.0,
        meta={"violation": None if judgement.appropriate else "length_guidance"},
    )
