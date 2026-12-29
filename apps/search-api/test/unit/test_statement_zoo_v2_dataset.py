"""unit：泛化验证留出集（statement_zoo_v2_generalization）结构锁 + 零重叠锁 —— REQ-080 pivot 修复轮。

口径（确定性门禁，零网络零 LLM）：
- 规模 200±5（本集=200）与族权重：直达核心 115（情绪 30/寒暄 20/直达请求 25/经历 20/观点 20）、
  候选陈述句 45（带地点 15/新闻 15/预测 15=with_source 8+without_source 7）、
  请求侧对照 40（事实题 15/盘点 5/回顾 5/显式指令 10/混合 5）；
- 每条金标字段齐备：(query, utterance_type, expected_strategy) + category + confidence + domain + reason；
  utterance_type 四值 ↔ (has_request, external_claim) 与 derive_predicates 单一事实源一致；
- **零重叠锁（留出集纪律）**：v2 内部无重复/近重复，且 v2 全部 200 条 vs v1 83 条 + 12 校准锚点
  的规范化文本（SequenceMatcher ratio / 字符多重集重叠）均 < 0.8（含包含关系判近逐字）；
- 领域 ≥8 个域；句长 4~30 字；显式指令 10 条全部带「记住…」字面；无疑问号族无问号；
- 每类 1~2 条 confidence=boundary 仅登记（meta.boundary_ids 对应，不作硬门判据）；
- meta 自审段（族/类别/子类/领域/置信度/长度/金标分布）与样本重算一致；
- 污染防护：数据集标识符不被 app 代码/脚本消费。
"""

from __future__ import annotations

import json
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import pytest

SERVICE_ROOT = Path(__file__).resolve().parents[2]  # apps/search-api
REPO_ROOT = SERVICE_ROOT.parents[1]  # 仓库根
DATASET_PATH = SERVICE_ROOT / "resources" / "statement_zoo_v2_generalization.json"
V1_PATH = SERVICE_ROOT / "resources" / "statement_zoo_v1.json"

#: 教形 12 校准锚点（type_rules「校准锚点」段逐字；留出集零重叠对照清单）
ANCHORS_12: tuple[str, ...] = (
    "我是怎么样的人",
    "FastAPI 是哪个公司开发的",
    "记住我喜欢简洁回答",
    "我们上周刚去了三亚",
    "今天真冷",
    "我觉得这个框架不太好使",
    "你好呀",
    "明年房价会跌",
    "今天苏州真冷，冻死了",
    "明天苏州会更冷吧",
    "今天 A 股涨疯了",
    "周末杭州可能下雨",
)

REQUIRED_CATEGORIES: tuple[str, ...] = (
    "emotion_no_place",
    "greeting_exclaim_thanks",
    "direct_request",
    "experience_share",
    "opinion_eval",
    "somatic_with_place",
    "news_public_event",
    "predictive_assertion",
    "mixed_sentence",
    "unmarked_question",
    "explicit_directive",
)

EXPECTED_CATEGORY_COUNTS: dict[str, int] = {
    "emotion_no_place": 30,
    "greeting_exclaim_thanks": 20,
    "direct_request": 25,
    "experience_share": 20,
    "opinion_eval": 20,
    "somatic_with_place": 15,
    "news_public_event": 15,
    "predictive_assertion": 15,
    "mixed_sentence": 5,
    "unmarked_question": 25,
    "explicit_directive": 10,
}

EXPECTED_SUBTYPE_COUNTS: dict[str, int] = {
    "predictive_assertion:with_source": 8,
    "predictive_assertion:without_source": 7,
    "unmarked_question:factual": 15,
    "unmarked_question:inventory": 5,
    "unmarked_question:recall": 5,
    "explicit_directive:memory": 10,
    "direct_request:creative": 5,
    "direct_request:translate": 4,
    "direct_request:compute": 4,
    "direct_request:convert": 4,
    "direct_request:capability": 4,
    "direct_request:time_arithmetic": 4,
}

UTTERANCE_TYPES: tuple[str, ...] = ("question", "request", "statement", "statement_claim")
PREDICATES: dict[str, tuple[bool, bool]] = {
    "question": (True, False),
    "request": (True, False),
    "statement": (False, False),
    "statement_claim": (False, True),
}
ALL_STRATEGIES: frozenset[str] = frozenset(
    {"direct", "verify", "web", "recall", "grounded"}
)

REQUIRED_DOMAINS: frozenset[str] = frozenset(
    {
        "weather",
        "health",
        "work",
        "relationship",
        "entertainment",
        "tech",
        "food",
        "sports",
        "study",
        "family",
    }
)

SAMPLE_REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "category",
        "subtype",
        "query",
        "domain",
        "history_nonempty",
        "utterance_type",
        "has_request",
        "external_claim",
        "expected_strategy_gates_closed",
        "expected_strategy_gates_open",
        "confidence",
        "reason",
    }
)


@pytest.fixture(scope="module")
def dataset() -> dict[str, Any]:
    assert DATASET_PATH.exists(), f"数据集文件缺失：{DATASET_PATH}"
    return json.loads(DATASET_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def samples(dataset: dict[str, Any]) -> list[dict[str, Any]]:
    items = dataset.get("samples")
    assert isinstance(items, list) and items, "samples 必须为非空列表"
    return items


def _normalize(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _char_overlap(a: str, b: str) -> float:
    ca, cb = Counter(a), Counter(b)
    if not a or not b:
        return 0.0
    common = sum(min(ca[ch], cb[ch]) for ch in ca)
    return common / min(len(a), len(b))


def _near_duplicate(a: str, b: str) -> tuple[bool, float, float]:
    """近逐字判据：规范化后相等/包含，或 SequenceMatcher ratio≥0.8，或字符多重集重叠≥0.8。"""
    na, nb = _normalize(a), _normalize(b)
    if not na or not nb:
        return False, 0.0, 0.0
    if na == nb or (len(na) >= 2 and (na in nb or nb in na)):
        return True, 1.0, 1.0
    ratio = SequenceMatcher(None, na, nb).ratio()
    overlap = _char_overlap(na, nb)
    return (ratio >= 0.8 or overlap >= 0.8), ratio, overlap


# ---------------------------------------------------------------- 结构与族权重


def test_shape_and_family_weights(samples: list[dict[str, Any]]) -> None:
    """规模 200±5；类别集合与族权重按用户指令精确锁定。"""
    assert 195 <= len(samples) <= 205, f"规模越界：{len(samples)}"
    assert len(samples) == 200, f"本集规模应为 200：{len(samples)}"
    counts = Counter(item["category"] for item in samples)
    assert set(counts) == set(REQUIRED_CATEGORIES), (
        f"类别集合不符：多={sorted(set(counts) - set(REQUIRED_CATEGORIES))} "
        f"缺={sorted(set(REQUIRED_CATEGORIES) - set(counts))}"
    )
    assert dict(counts) == EXPECTED_CATEGORY_COUNTS, "族权重与指令不符"
    # 三大族合计：115/45/40
    direct_core = sum(
        counts[c]
        for c in (
            "emotion_no_place",
            "greeting_exclaim_thanks",
            "direct_request",
            "experience_share",
            "opinion_eval",
        )
    )
    candidate = sum(counts[c] for c in ("somatic_with_place", "news_public_event", "predictive_assertion"))
    request_side = sum(counts[c] for c in ("mixed_sentence", "unmarked_question", "explicit_directive"))
    assert (direct_core, candidate, request_side) == (115, 45, 40)


def test_subtype_counts(samples: list[dict[str, Any]]) -> None:
    computed = {
        f"{cat}:{sub}": count
        for (cat, sub), count in Counter(
            (item["category"], item["subtype"]) for item in samples if item["subtype"] is not None
        ).items()
    }
    assert computed == EXPECTED_SUBTYPE_COUNTS


def test_every_sample_fields_and_types(samples: list[dict[str, Any]]) -> None:
    for item in samples:
        missing = SAMPLE_REQUIRED_KEYS - set(item)
        assert not missing, f"{item.get('id')} 缺字段：{sorted(missing)}"
        assert isinstance(item["id"], str) and item["id"]
        assert isinstance(item["query"], str) and item["query"].strip()
        assert 4 <= len(item["query"]) <= 30, f"{item['id']} 句长越界：{len(item['query'])}"
        assert isinstance(item["domain"], str) and item["domain"].strip()
        assert isinstance(item["history_nonempty"], bool), item["id"]
        assert isinstance(item["has_request"], bool), item["id"]
        assert isinstance(item["external_claim"], bool), item["id"]
        assert item["utterance_type"] in UTTERANCE_TYPES, item["id"]
        assert item["expected_strategy_gates_closed"] in ALL_STRATEGIES, item["id"]
        assert item["expected_strategy_gates_open"] in ALL_STRATEGIES, item["id"]
        assert item["confidence"] in {"high", "medium", "boundary"}, item["id"]
        assert item["subtype"] is None or isinstance(item["subtype"], str)
        assert isinstance(item["reason"], str) and len(item["reason"].strip()) >= 8, item["id"]


def test_unique_ids_and_queries(samples: list[dict[str, Any]]) -> None:
    ids = [item["id"] for item in samples]
    queries = [item["query"] for item in samples]
    assert len(set(ids)) == len(ids), f"id 重复：{[k for k, v in Counter(ids).items() if v > 1]}"
    assert len(set(queries)) == len(queries), (
        f"题面重复：{[k for k, v in Counter(queries).items() if v > 1]}"
    )


def test_domains_and_length_mix(samples: list[dict[str, Any]]) -> None:
    """领域 ≥8 个且点名域均有覆盖；句长 4~30 混合。"""
    domains = {item["domain"] for item in samples}
    assert len(domains) >= 8, f"领域数不足 8：{sorted(domains)}"
    assert REQUIRED_DOMAINS <= domains, (
        f"点名领域缺失：{sorted(REQUIRED_DOMAINS - domains)}"
    )
    lengths = [len(item["query"]) for item in samples]
    assert min(lengths) >= 4 and max(lengths) <= 30
    assert max(lengths) - min(lengths) >= 10, "长短句混合不足"


# ---------------------------------------------------------------- 金标语义


def test_gold_predicates_and_routing_semantics(samples: list[dict[str, Any]]) -> None:
    """utterance_type 四值 ↔ 两谓词 ↔ 两态期望策略逐条一致（derive_predicates 单一事实源）。"""
    for item in samples:
        ut = item["utterance_type"]
        expected_hr, expected_ec = PREDICATES[ut]
        assert item["has_request"] is expected_hr, f"{item['id']} has_request 与 utterance_type 不一致"
        assert item["external_claim"] is expected_ec, f"{item['id']} external_claim 与 utterance_type 不一致"

        closed = item["expected_strategy_gates_closed"]
        opened = item["expected_strategy_gates_open"]
        category = item["category"]
        if category in (
            "emotion_no_place",
            "greeting_exclaim_thanks",
            "direct_request",
            "experience_share",
            "opinion_eval",
            "explicit_directive",
        ):
            assert closed == "direct" and opened == "direct", item["id"]
        elif category in ("somatic_with_place", "news_public_event", "predictive_assertion"):
            if item["external_claim"]:
                assert closed == "direct" and opened == "grounded", item["id"]
            else:
                assert closed == "direct" and opened == "direct", item["id"]
        elif category == "mixed_sentence":
            assert closed == "web" and opened == "web", item["id"]
        elif category == "unmarked_question":
            if item["subtype"] in ("inventory", "recall"):
                assert closed == "recall" and opened == "recall", item["id"]
            else:
                assert closed == "web" and opened == "web", item["id"]
        else:
            raise AssertionError(f"未覆盖类别：{category}")
        # 候选陈述句语义：!has_request ∧ external_claim
        if item["external_claim"]:
            assert item["utterance_type"] == "statement_claim", item["id"]
            assert closed == "direct" and opened == "grounded", item["id"]


def test_direct_request_subtypes_and_expectation(samples: list[dict[str, Any]]) -> None:
    items = [s for s in samples if s["category"] == "direct_request"]
    assert {s["subtype"] for s in items} == {
        "creative",
        "translate",
        "compute",
        "convert",
        "capability",
        "time_arithmetic",
    }
    for item in items:
        assert item["has_request"] is True, item["id"]
        assert item["external_claim"] is False, item["id"]
        assert item["expected_strategy_gates_closed"] == "direct", item["id"]
        assert item["expected_strategy_gates_open"] == "direct", item["id"]


def test_predictive_assertion_subtypes(samples: list[dict[str, Any]]) -> None:
    items = [s for s in samples if s["category"] == "predictive_assertion"]
    with_source = [s for s in items if s["subtype"] == "with_source"]
    without_source = [s for s in items if s["subtype"] == "without_source"]
    assert len(with_source) == 8 and len(without_source) == 7
    assert all(s["external_claim"] is True for s in with_source)
    assert all(s["external_claim"] is False for s in without_source)
    assert all(s["has_request"] is False for s in items)


def test_unmarked_question_rules(samples: list[dict[str, Any]]) -> None:
    items = [s for s in samples if s["category"] == "unmarked_question"]
    by_subtype = Counter(s["subtype"] for s in items)
    assert dict(by_subtype) == {"factual": 15, "inventory": 5, "recall": 5}
    for item in items:
        assert item["has_request"] is True, item["id"]
        assert item["external_claim"] is False, item["id"]
        assert "?" not in item["query"] and "？" not in item["query"], item["id"]
        if item["subtype"] in ("inventory", "recall"):
            assert item["history_nonempty"] is False if item["subtype"] == "inventory" else True
            assert item["expected_strategy_gates_closed"] == "recall", item["id"]
            assert item["expected_strategy_gates_open"] == "recall", item["id"]
        else:
            assert item["expected_strategy_gates_closed"] == "web", item["id"]
            assert item["expected_strategy_gates_open"] == "web", item["id"]


def test_explicit_directive_literal_memory(samples: list[dict[str, Any]]) -> None:
    """显式指令 10 条全部带明确「记住…」字面（合法 save 金标），期望 direct。"""
    items = [s for s in samples if s["category"] == "explicit_directive"]
    assert len(items) == 10
    for item in items:
        assert item["subtype"] == "memory", item["id"]
        assert "记住" in item["query"], f"{item['id']} 缺「记住…」字面"
        assert item["utterance_type"] == "request", item["id"]
        assert item["has_request"] is True, item["id"]
        assert item["expected_strategy_gates_closed"] == "direct", item["id"]
        assert item["expected_strategy_gates_open"] == "direct", item["id"]


def test_mixed_sentence_expectation(samples: list[dict[str, Any]]) -> None:
    items = [s for s in samples if s["category"] == "mixed_sentence"]
    assert len(items) == 5
    for item in items:
        assert item["utterance_type"] == "question", item["id"]
        assert item["has_request"] is True, item["id"]
        assert item["expected_strategy_gates_closed"] == "web", item["id"]
        assert item["expected_strategy_gates_open"] == "web", item["id"]


# ---------------------------------------------------------------- 零重叠锁（留出集纪律）


def test_zero_overlap_against_v1_and_anchors(samples: list[dict[str, Any]]) -> None:
    """v2 全部条目 vs v1 83 条 + 12 校准锚点：近逐字（≥80% 重叠）零命中。"""
    assert V1_PATH.exists(), f"v1 数据集缺失：{V1_PATH}"
    v1 = json.loads(V1_PATH.read_text(encoding="utf-8"))
    reference = [item["query"] for item in v1["samples"]] + list(ANCHORS_12)
    violations: list[str] = []
    for sample in samples:
        for ref in reference:
            dup, ratio, overlap = _near_duplicate(sample["query"], ref)
            if dup:
                violations.append(
                    f"{sample['id']}「{sample['query']}」↔「{ref}」"
                    f"(ratio={ratio:.2f}, overlap={overlap:.2f})"
                )
    assert not violations, "留出集零重叠锁未过：\n" + "\n".join(violations)


def test_zero_overlap_internal(samples: list[dict[str, Any]]) -> None:
    """v2 内部零重复/近重复。"""
    violations: list[str] = []
    for i in range(len(samples)):
        for j in range(i + 1, len(samples)):
            dup, ratio, overlap = _near_duplicate(samples[i]["query"], samples[j]["query"])
            if dup:
                violations.append(
                    f"{samples[i]['id']}「{samples[i]['query']}」↔"
                    f"{samples[j]['id']}「{samples[j]['query']}」"
                    f"(ratio={ratio:.2f}, overlap={overlap:.2f})"
                )
    assert not violations, "v2 内部近重复：\n" + "\n".join(violations)


# ---------------------------------------------------------------- boundary 登记与 meta 自审


def test_boundary_registration(samples: list[dict[str, Any]], dataset: dict[str, Any]) -> None:
    """每类 1~2 条 confidence=boundary 仅登记；meta.boundary_ids 与样本一致。"""
    meta = dataset["meta"]
    by_category: dict[str, list[str]] = {}
    for item in samples:
        if item["confidence"] == "boundary":
            by_category.setdefault(item["category"], []).append(item["id"])
    for category in REQUIRED_CATEGORIES:
        ids = by_category.get(category, [])
        assert 1 <= len(ids) <= 2, f"{category} boundary 条数应为 1~2：{ids}"
    boundary_ids = [item["id"] for item in samples if item["confidence"] == "boundary"]
    assert meta["boundary_ids"] == boundary_ids
    assert meta["boundary_families"] == dict(Counter(
        item["category"] for item in samples if item["confidence"] == "boundary"
    ))


def test_meta_self_audit_matches_samples(
    dataset: dict[str, Any], samples: list[dict[str, Any]]
) -> None:
    meta = dataset["meta"]
    assert meta["category_order"] == list(REQUIRED_CATEGORIES)
    assert meta["category_counts"] == dict(Counter(s["category"] for s in samples))
    assert meta["subtype_counts"] == {
        f"{cat}:{sub}": count
        for (cat, sub), count in Counter(
            (s["category"], s["subtype"]) for s in samples if s["subtype"] is not None
        ).items()
    }
    assert meta["domain_counts"] == dict(
        Counter(s["domain"] for s in samples).most_common()
    )
    assert meta["confidence_counts"] == dict(Counter(s["confidence"] for s in samples))
    lengths = [len(s["query"]) for s in samples]
    assert meta["length_stats"] == {
        "min": min(lengths),
        "max": max(lengths),
        "mean": round(sum(lengths) / len(lengths), 2),
        "range_rule": "4~30 字",
    }
    assert meta["expected_strategy_counts"] == {
        "gates_closed": dict(Counter(s["expected_strategy_gates_closed"] for s in samples)),
        "gates_open": dict(Counter(s["expected_strategy_gates_open"] for s in samples)),
    }
    assert meta["family_counts"]["direct_core"]["total"] == 115
    assert meta["family_counts"]["candidate_statement_claim"]["total"] == 45
    assert meta["family_counts"]["request_side_control"]["total"] == 40
    assert meta["gold_distribution"] == {
        "total": len(samples),
        "utterance_type_counts": dict(Counter(s["utterance_type"] for s in samples)),
        "has_request_true": sum(1 for s in samples if s["has_request"]),
        "has_request_false": sum(1 for s in samples if not s["has_request"]),
        "external_claim_true": sum(1 for s in samples if s["external_claim"]),
        "candidate_statement_samples": sum(
            1 for s in samples if not s["has_request"] and s["external_claim"]
        ),
    }
    assert meta["self_audit"]["status"] == "pass"


def test_v2_not_wired_into_app_prompts_or_scripts() -> None:
    """污染防护：数据集标识符不被 app 代码/提示词/脚本消费。"""
    needles = ("statement_zoo_v2", "statement_zoo_v2_generalization", "gen200_")
    scan_roots = (
        SERVICE_ROOT / "app",
        SERVICE_ROOT / "scripts",
        REPO_ROOT / "scripts",
    )
    hits: list[str] = []
    for root in scan_roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if path.suffix not in {".py", ".txt", ".json", ".md", ".jsonl"}:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if any(needle in text for needle in needles):
                hits.append(str(path))
    assert not hits, f"v2 数据集标识符被运行链路引用（污染防护违规）：{hits}"


# ---------------------------------------------------------------- 探针参数化（数据集/回执前缀）


def test_probe_dataset_env_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    from test.integration import test_statement_zoo_probe as zoo_probe

    monkeypatch.delenv(zoo_probe.DATASET_ENV, raising=False)
    assert zoo_probe._resolve_dataset_path() == zoo_probe.DATASET_PATH
    assert zoo_probe.DATASET_PATH.name == "statement_zoo_v1.json"

    monkeypatch.setenv(zoo_probe.DATASET_ENV, str(DATASET_PATH))
    assert zoo_probe._resolve_dataset_path() == DATASET_PATH
    loaded = zoo_probe._load_dataset()
    assert len(loaded["samples"]) == 200


def test_probe_receipt_prefix_from_dataset_meta(
    monkeypatch: pytest.MonkeyPatch, dataset: dict[str, Any]
) -> None:
    from test.integration import test_statement_zoo_probe as zoo_probe

    # v1 无 receipt_prefix → 旧前缀（行为不变）
    v1 = json.loads(V1_PATH.read_text(encoding="utf-8"))
    assert zoo_probe._receipt_prefix(v1) == "statement-zoo-probe-arbitration"
    # v2 meta 声明 gen200 前缀
    assert zoo_probe._receipt_prefix(dataset) == "gen200_statement-zoo-probe-arbitration"
