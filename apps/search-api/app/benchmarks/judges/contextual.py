"""检索信噪比判分（D6/D7——setops.deterministic_prefilter 打底零 LLM + judge 精判残余）。

计分口径（信噪比分母=期望集+判噪残余；漏检=召回惩罚进分母）：
- score = hits / (len(expected_keys) + noise_count)，其中 noise = extra 残余经恰
  1 次 judge 判**不相关**的条目数（judge 判相关 → 不计噪声——同文档多路径/归一
  差异类信号）；
- 残余空（extra 为空）→ 零 judge（确定性收口）；
- 缺 expected_docs → not_applicable（开放网络子集，D7）；检索空集 → score 0.0。
**不要求 expected_output**（本维度签名零该参——信噪比只关检索面）。
"""

from typing import Any

from pydantic import BaseModel, Field

from app.benchmarks.capture import JudgingInput
from app.benchmarks.pipeline import DimensionVerdict
from app.benchmarks.setops import build_citation_keys, deterministic_prefilter
from app.benchmarks.state_machine import STATUS_NOT_APPLICABLE, classify

#: A31 维度名
DIMENSION = "contextual"

#: 阈值（D7 classify 缺省口径）
CONTEXTUAL_THRESHOLD = 0.8


class ExtraRelevance(BaseModel):
    """残余精判 judge 输出：extra 键 → 是否相关（相关不计噪声）。"""

    relevant: dict[str, bool] = Field(description="extra 来源键 → 相关性")


async def judge_contextual_relevancy(
    judging_input: JudgingInput,
    *,
    judge_client: Any,
) -> DimensionVerdict:
    """检索信噪比：setops 三集合打底 → 残余恰 1 次 judge 判噪 → 比值 classify。"""
    expected_docs = judging_input.expected_docs
    if not expected_docs:
        return DimensionVerdict(dimension=DIMENSION, status=STATUS_NOT_APPLICABLE)

    cited_keys = build_citation_keys(
        entry for entry in judging_input.retrieval_context if isinstance(entry, dict)
    )
    expected_keys = build_citation_keys(
        entry for entry in expected_docs if isinstance(entry, dict)
    )
    hits, missed, extra = deterministic_prefilter(cited_keys, expected_keys)

    noise_count = 0
    judge_meta: dict[str, Any] = {"missed": sorted(missed)[:5], "extra": sorted(extra)[:5]}
    if extra:
        # ── 残余精判（恰 1 次 judge）：extra 条目相关性（同文档多路径类信号不计噪）──
        extra_list = sorted(extra)
        prompt = (
            "你是检索信噪评估器。判断以下被检索回来、但不在期望文档清单中的来源是否与"
            "【问题】实质相关（同文档不同路径/镜像转写=相关；无关页面=噪声）。\n"
            "【问题】: " + judging_input.query + "\n"
            "【期望文档清单】: " + ", ".join(sorted(expected_keys)) + "\n"
            "【多余来源】:\n" + "\n".join(extra_list) + "\n"
            f'输出 JSON：{{"relevant": {{"<来源键>": true|false, ...}}}}——须覆盖全部 {len(extra_list)} 项。'
        )
        relevance = await judge_client.judge_structured(prompt, ExtraRelevance)
        noise_count = sum(
            1 for key in extra_list if not relevance.relevant.get(key, False)
        )
        judge_meta["noise_judged"] = noise_count

    denominator = len(expected_keys) + noise_count
    score = round(len(hits) / denominator, 4) if denominator else 0.0
    if not judging_input.retrieval_context:
        score = 0.0  # 检索空集：零信号恒 0（避免 0/0 误判）
    return DimensionVerdict(
        dimension=DIMENSION,
        status=classify(score, threshold=CONTEXTUAL_THRESHOLD),
        score=score,
        meta=judge_meta,
    )
