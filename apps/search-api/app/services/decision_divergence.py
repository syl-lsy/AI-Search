"""decision 分歧样本纯逻辑（data-model.md §1.21 v1.26 / 方案 §2.3+§3.3+§5）。

三纯函数（零 IO 零网络零日志——TurnRunner 旁路落库的判定与格式化全部收口于此，
保证可单测、可复算）：

- `diff_decisions`：三字段（query_type / search_strategy / answerable）逐位比较 →
  位图（bit0/bit1/bit2）；
- `compute_query_hash`：`sha256(canonical_json({"q": norm(query), "h": [[norm(q), a_head], ...]}))`
  ——去重键（NFKC + 首尾剥离 + 连续空白折叠，**不 casefold**；history 入参）；
- `build_sample`：跳过规则（开关关 / mode≠fast / 无载荷 / light 兜底帧 / mask=0）+
  行字段构造（含 B13 sanitizer 检测面的 pii_hit 标记——只检测不脱敏，零 LLM）。

纪律（§5）：日志/告警零 query 内容（调用方只记 sample id、mask、计数）；本模块不
落任何日志。safety_shadow 仅落列供标注参考，**不参与分歧比较**（light 侧无对照值）。
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from app.agent.mode import is_fast_mode
from app.agent.safety import detect_pii
from app.agent.state import QueryType, SearchStrategy

__all__ = [
    "MASK_ANSWERABLE",
    "MASK_QUERY_TYPE",
    "MASK_SEARCH_STRATEGY",
    "build_sample",
    "compute_query_hash",
    "diff_decisions",
    "enum_violations",
    "query_hits_pii",
    "sample_enums_valid",
]

#: 歧义/枚举值域（与 decision 契约逐字一致——`Literal` 别名运行时取值走 `__args__`）
_QUERY_TYPES = frozenset(getattr(QueryType, "__args__", ()))
_SEARCH_STRATEGIES = frozenset(getattr(SearchStrategy, "__args__", ()))

#: 分歧位图（§1.21 divergence_mask：bit0=query_type、bit1=search_strategy、
#: bit2=answerable；恒 >0 才落行——OQ-04 三字段任一不一致即入库）
MASK_QUERY_TYPE = 1
MASK_SEARCH_STRATEGY = 2
MASK_ANSWERABLE = 4

#: sample_kind 恒值（预留 agreement——未来阴性对照零迁移）
SAMPLE_KIND_DIVERGENCE = "divergence"


def _norm(text: Any) -> str:
    """单项规范化：NFKC + 首尾空白剥离 + 连续空白折叠（**不 casefold**）。

    避免把仅大小写不同的实体名并成一条（§2.3）。
    """
    if not isinstance(text, str):
        text = str(text or "")
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _history_pairs(history: Any) -> list[list[str]]:
    """history（`[{q, a_head}]`）→ 规范化 canonical 对 `[[norm(q), a_head], ...]`。

    q 参与规范化、a_head 原样（契约 canonical 结构 §2.3）；非 Mapping 条目丢弃；
    非 list 视同空历史。
    """
    if not isinstance(history, list):
        return []
    pairs: list[list[str]] = []
    for item in history:
        if not isinstance(item, Mapping):
            continue
        pairs.append([_norm(item.get("q")), str(item.get("a_head") or "")])
    return pairs


def diff_decisions(decision: Mapping[str, Any], light: Mapping[str, Any]) -> int:
    """三字段比较 → 位图（OR 语义：任一不一致即置位）。"""
    mask = 0
    if decision.get("query_type") != light.get("query_type"):
        mask |= MASK_QUERY_TYPE
    if decision.get("search_strategy") != light.get("search_strategy"):
        mask |= MASK_SEARCH_STRATEGY
    # answerable 按布尔真值比较（True/1 等价）
    if bool(decision.get("answerable")) != bool(light.get("answerable")):
        mask |= MASK_ANSWERABLE
    return mask


def compute_query_hash(query: Any, history: Any) -> str:
    """去重 hash：`sha256(canonical_json({"q": norm(query), "h": [...history]}))`。

    canonical_json = `json.dumps(..., ensure_ascii=False, sort_keys=True,
    separators=(",", ":"))`（稳定序列化）；64 位十六进制。
    """
    payload = {"q": _norm(query), "h": _history_pairs(history)}
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def query_hits_pii(query: Any, history: Any) -> bool:
    """PII 命中标记（B13 sanitizer 检测面——只检测不脱敏、纯函数、零 LLM）。

    query 原文命中或任一 history.a_head 命中即 True（§5 OQ-02 选项 A）。
    """
    if query and detect_pii(str(query)):
        return True
    if isinstance(history, Sequence) and not isinstance(history, (str, bytes)):
        for item in history:
            if isinstance(item, Mapping):
                a_head = item.get("a_head")
                if a_head and detect_pii(str(a_head)):
                    return True
    return False


def _aligned_light_answerable(search_strategy: Any, answerable: Any) -> bool:
    """light answerable 护栏对齐（§3.3：verify→True / direct/recall→False / web 保留）。

    委托 `decision_client.align_answerable` 单一事实源（与生产同规则）。
    """
    from app.agent.decision_client import align_answerable

    return align_answerable(str(search_strategy), bool(answerable))


def _norm_enum(value: Any) -> str | None:
    """枚举字段归一：非字符串 → None；字符串首尾空白剥离（decision/light 两侧对称）。"""
    return value.strip() if isinstance(value, str) else None


def sample_enums_valid(
    decision_query_type: Any,
    decision_search_strategy: Any,
    light_query_type: Any,
    light_search_strategy: Any,
) -> bool:
    """四枚举列合法性（QueryType 八值 / SearchStrategy 四值）。

    非法 LLM 输出（越出枚举）→ False——调用方据此跳过采集并留痕（不抛异常、不落
    脏行，§1.21 取值合法性由应用层 schema 校验承担）。
    """
    return (
        decision_query_type in _QUERY_TYPES
        and decision_search_strategy in _SEARCH_STRATEGIES
        and light_query_type in _QUERY_TYPES
        and light_search_strategy in _SEARCH_STRATEGIES
    )


def enum_violations(
    decision_query_type: Any,
    decision_search_strategy: Any,
    light_query_type: Any,
    light_search_strategy: Any,
) -> list[str]:
    """**已给值但越界**的枚举列名（供调用方告警留痕；缺失/None 不计——那是另一路径）。

    与 `sample_enums_valid` 的分工：本函数只识别「非法 LLM 输出」（已给字符串但 ∉ 枚举），
    返回列名列表（零值回显）；用于调用方带 turn_id 的告警定位，避免把 None/缺失误报为
    「枚举非法」；`sample_enums_valid` 是落行前的全量合法性闸（含缺失）。
    """
    out: list[str] = []
    if isinstance(decision_query_type, str) and decision_query_type.strip() not in _QUERY_TYPES:
        out.append("decision_query_type")
    if (
        isinstance(decision_search_strategy, str)
        and decision_search_strategy.strip() not in _SEARCH_STRATEGIES
    ):
        out.append("decision_search_strategy")
    if isinstance(light_query_type, str) and light_query_type.strip() not in _QUERY_TYPES:
        out.append("light_query_type")
    if (
        isinstance(light_search_strategy, str)
        and light_search_strategy.strip() not in _SEARCH_STRATEGIES
    ):
        out.append("light_search_strategy")
    return out


def build_sample(
    *,
    mode: str,
    turn_status: str,
    query: str,
    query_lang: str,
    history: Any,
    final_state: Mapping[str, Any],
    shadow_extra: Mapping[str, Any] | None,
    shadow_collect: bool,
    rewrite_pass_count: int,
) -> dict[str, Any] | None:
    """分歧轮 → 样本行字段 dict；任一跳过规则命中返回 None。

    跳过规则（§3.1/§3.2，顺序即语义）：
    1. 采集开关关（shadow_collect False）；
    2. 非 fast（deep 轮无 rewrite/decision）；
    3. 无 shadow 载荷（decision 未以 shadow 模式产出）；
    4. light 兜底帧（selected frame extra 含 `fallback` 键——非真实分类）；
    5. decision_shadow 子载荷非 Mapping（形态异常防御）；
    6. light 侧 query_type/search_strategy 缺失或非字符串（异常态防御）；
    7. **枚举列非法**（decision/light 的 query_type ∉ QueryType 八值或
       search_strategy ∉ SearchStrategy 四值——非法 LLM 输出导致该轮样本跳过，
       调用方告警留痕；不抛异常、不落脏行）；
    8. mask == 0（三字段全一致——仅分歧入库）。

    行字段（§1.21 列语义）：decision 侧取 shadow 观测载荷、light 侧取 final_state
    （answerable 经 `align_answerable` 对齐终值，两侧同纪律可比）；两枚举列首尾
    空白剥离（与 light 侧对称）。
    """
    if not shadow_collect:
        return None
    if not is_fast_mode(mode):
        return None
    if not shadow_extra:
        return None
    if "fallback" in shadow_extra:
        return None
    observation = shadow_extra.get("decision_shadow")
    if not isinstance(observation, Mapping):
        return None

    light_query_type = final_state.get("query_type")
    light_search_strategy = final_state.get("search_strategy")
    if not isinstance(light_query_type, str) or not light_query_type.strip():
        return None
    if not isinstance(light_search_strategy, str) or not light_search_strategy.strip():
        return None
    light_answerable = _aligned_light_answerable(
        light_search_strategy, final_state.get("answerable_from_knowledge")
    )

    decision_query_type = _norm_enum(observation.get("query_type"))
    decision_search_strategy = _norm_enum(observation.get("search_strategy"))
    light_qt = light_query_type.strip()
    light_ss = light_search_strategy.strip()
    # 枚举列合法性（§1.21 取值校验应用层承担；非法 → 跳过采集，调用方留痕）
    if not sample_enums_valid(
        decision_query_type, decision_search_strategy, light_qt, light_ss
    ):
        return None

    decision = {
        "query_type": decision_query_type,
        "search_strategy": decision_search_strategy,
        "answerable": bool(observation.get("answerable")),
    }
    light = {
        "query_type": light_qt,
        "search_strategy": light_ss,
        "answerable": light_answerable,
    }
    mask = diff_decisions(decision, light)
    if mask == 0:
        return None

    sources = observation.get("decision_source_fields")
    confidence = observation.get("confidence")
    history_list = history if isinstance(history, list) else []
    return {
        "sample_kind": SAMPLE_KIND_DIVERGENCE,
        "query": str(query or ""),
        "query_hash": compute_query_hash(query, history),
        "query_lang": str(query_lang or ""),
        "history": history_list,
        "pii_hit": query_hits_pii(query, history_list),
        "decision_query_type": str(decision["query_type"]),
        "decision_search_strategy": str(decision["search_strategy"]),
        "decision_answerable": bool(decision["answerable"]),
        "decision_safety_shadow": (
            str(observation["safety_shadow"])
            if isinstance(observation.get("safety_shadow"), str)
            else None
        ),
        "decision_sources": dict(sources) if isinstance(sources, Mapping) else {},
        "decision_confidence": dict(confidence) if isinstance(confidence, Mapping) else {},
        "light_query_type": light["query_type"],
        "light_search_strategy": light["search_strategy"],
        "light_answerable": light["answerable"],
        "divergence_mask": mask,
        "rewrite_pass_count": int(rewrite_pass_count),
        "turn_status": str(turn_status),
    }
