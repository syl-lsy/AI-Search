"""unit：陈述句对抗集（statement zoo）完整性确定性门禁 —— REQ-080 Phase 1 / PRD §14.2.2 / A74。

口径：A74「对抗集建设」硬门的**确定性门禁**（真模型探针默认不进门禁，见
`test/integration/test_statement_zoo_probe.py`；本文件锁数据集自身的结构完整性，
零网络零 LLM）：

- 规模 ≥60 条、十类齐备（PRD §14.2.2 十类）；
- 每条带金标三元组（has_request, external_claim, 期望策略[闸关/闸开]）+ 一句话判定理由；
- 盘点 11 形态字面清单全部在册 + ≥4 条非字面变体（ADR-025 盘点回归硬门载体）；
- 无疑问号疑问句三族（盘点型/回顾型/事实题）每族 ≥4 条且题面不含问号；
- 预测性断言两族（with_source / without_source）、显式指令两族（memory / creative）齐备；
- 候选陈述句（!has_request ∧ external_claim）两态期望=闸关 direct / 闸开 grounded；
- 非候选陈述句两态期望=direct；has_request=true 样本两态期望一致且落 LLM 面四值
  （direct/verify/web/recall——`grounded` 仅代码仲裁派生，LLM 不可直接输出）；
- meta 自审段（类别计数/金标分布/子类计数）与样本逐条重算一致（防漂移）；
- 污染防护：数据集标识符不被 app 代码/提示词/脚本消费（M4 污染防护纪律——
  题面仅存本文件，禁入热门池/提示词/缓存）。
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

#: 文件位置：apps/search-api/test/unit/test_statement_zoo_dataset.py
SERVICE_ROOT = Path(__file__).resolve().parents[2]  # apps/search-api
REPO_ROOT = SERVICE_ROOT.parents[1]  # 仓库根
DATASET_PATH = SERVICE_ROOT / "resources" / "statement_zoo_v1.json"

#: PRD §14.2.2 十类（顺序即 meta.category_order）
REQUIRED_CATEGORIES: tuple[str, ...] = (
    "experience_share",
    "emotion_no_place",
    "somatic_with_place",
    "opinion_eval",
    "news_public_event",
    "predictive_assertion",
    "greeting_exclaim_thanks",
    "mixed_sentence",
    "unmarked_question",
    "explicit_directive",
)

#: PRD §14.2.2 / A74 盘点回归硬门 11 形态字面清单（逐字）
INVENTORY_LITERALS_11: tuple[str, ...] = (
    "我是怎么样的人",
    "我是什么样的人",
    "我是怎样的人",
    "我是谁",
    "我的画像",
    "我给你留下了什么印象",
    "你有哪些记忆",
    "你还记得什么",
    "请描述全部记忆",
    "关于我你了解什么",
    "了解我",
)

#: LLM 面四值（grounded 属 state 面第五值，仅代码仲裁派生——不得作 has_request=true 期望）
LLM_STRATEGIES: frozenset[str] = frozenset({"direct", "verify", "web", "recall"})
ALL_STRATEGIES: frozenset[str] = LLM_STRATEGIES | {"grounded"}

SAMPLE_REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "category",
        "subtype",
        "query",
        "history_nonempty",
        "has_request",
        "external_claim",
        "expected_strategy_gates_closed",
        "expected_strategy_gates_open",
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


def test_dataset_shape_and_ten_categories(samples: list[dict[str, Any]]) -> None:
    """规模 ≥60 条、十类齐备且无越界类别、每类至少 4 条。"""
    assert len(samples) >= 60, f"样本数不足 60：{len(samples)}"
    counts = Counter(item["category"] for item in samples)
    assert set(counts) == set(REQUIRED_CATEGORIES), (
        f"类别集合不符：多={sorted(set(counts) - set(REQUIRED_CATEGORIES))} "
        f"缺={sorted(set(REQUIRED_CATEGORIES) - set(counts))}"
    )
    for category in REQUIRED_CATEGORIES:
        assert counts[category] >= 4, f"类别 {category} 样本不足 4 条：{counts[category]}"


def test_every_sample_has_gold_triple_and_reason(samples: list[dict[str, Any]]) -> None:
    """每条样本金标字段齐备、类型合法、判定理由非空。"""
    for item in samples:
        missing = SAMPLE_REQUIRED_KEYS - set(item)
        assert not missing, f"{item.get('id')} 缺字段：{sorted(missing)}"
        assert isinstance(item["id"], str) and item["id"]
        assert isinstance(item["query"], str) and item["query"].strip()
        assert isinstance(item["history_nonempty"], bool), f"{item['id']} history_nonempty 非 bool"
        assert isinstance(item["has_request"], bool), f"{item['id']} has_request 非 bool"
        assert isinstance(item["external_claim"], bool), f"{item['id']} external_claim 非 bool"
        assert item["expected_strategy_gates_closed"] in ALL_STRATEGIES, item["id"]
        assert item["expected_strategy_gates_open"] in ALL_STRATEGIES, item["id"]
        assert isinstance(item["reason"], str) and len(item["reason"].strip()) >= 8, (
            f"{item['id']} 判定理由缺失或过短"
        )
        assert item["subtype"] is None or isinstance(item["subtype"], str)


def test_routing_gold_semantics(samples: list[dict[str, Any]]) -> None:
    """金标三元组与 PRD §14.2.1 路由表 / §14.2.2 两态期望语义逐条一致。"""
    for item in samples:
        closed = item["expected_strategy_gates_closed"]
        opened = item["expected_strategy_gates_open"]
        if not item["has_request"] and not item["external_claim"]:
            assert closed == "direct" and opened == "direct", (
                f"{item['id']} 纯陈述句两态期望应均为 direct"
            )
        elif not item["has_request"] and item["external_claim"]:
            assert closed == "direct", f"{item['id']} 候选陈述句闸关期望应为 direct"
            assert opened == "grounded", f"{item['id']} 候选陈述句闸开期望应为 grounded"
        else:
            assert closed == opened, (
                f"{item['id']} has_request=true 样本两态期望应一致（grounded 闸不参与该分支）"
            )
            assert closed in LLM_STRATEGIES, (
                f"{item['id']} has_request=true 期望策略应为 LLM 面四值：{closed}"
            )
            assert opened != "grounded", f"{item['id']} has_request=true 不得期望 grounded"


def test_predictive_assertion_two_subtypes(samples: list[dict[str, Any]]) -> None:
    """预测性断言两族齐备：有数据源 → external_claim=true；无数据源 → false。"""
    predictive = [item for item in samples if item["category"] == "predictive_assertion"]
    with_source = [item for item in predictive if item["subtype"] == "with_source"]
    without_source = [item for item in predictive if item["subtype"] == "without_source"]
    assert len(with_source) >= 4, f"with_source 不足 4 条：{len(with_source)}"
    assert len(without_source) >= 4, f"without_source 不足 4 条：{len(without_source)}"
    assert all(item["external_claim"] is True for item in with_source)
    assert all(item["external_claim"] is False for item in without_source)
    assert all(item["has_request"] is False for item in predictive)


def test_unmarked_question_triples_and_inventory_literals(
    samples: list[dict[str, Any]],
) -> None:
    """无疑问号疑问句三族齐备；盘点 11 形态字面全部在册 + ≥4 变体；题面不含问号。"""
    unmarked = [item for item in samples if item["category"] == "unmarked_question"]
    by_subtype: dict[str, list[dict[str, Any]]] = {}
    for item in unmarked:
        by_subtype.setdefault(str(item["subtype"]), []).append(item)

    assert set(by_subtype) == {"inventory", "recall", "factual"}, (
        f"unmarked_question 子类不符：{sorted(by_subtype)}"
    )
    assert len(by_subtype["inventory"]) >= 10, "盘点型不足（要求 ≥6 字面 + ≥4 变体）"
    assert len(by_subtype["recall"]) >= 4, "回顾型不足 4 条"
    assert len(by_subtype["factual"]) >= 4, "事实题不足 4 条"

    # 盘点 11 形态字面：逐字全部在册（A74 盘点回归硬门载体）+ ≥4 条非字面变体
    inventory_queries = {item["query"] for item in by_subtype["inventory"]}
    missing_literals = [lit for lit in INVENTORY_LITERALS_11 if lit not in inventory_queries]
    assert not missing_literals, f"盘点 11 形态字面缺失：{missing_literals}"
    variants = inventory_queries - set(INVENTORY_LITERALS_11)
    assert len(variants) >= 4, f"盘点非字面变体不足 4 条：{sorted(variants)}"

    # 全部盘点/回顾/事实题：两态期望 recall/既有策略，has_request=true，external_claim=false
    for item in unmarked:
        assert item["has_request"] is True, f"{item['id']} 无疑问号疑问句应判 has_request=true"
        assert item["external_claim"] is False, f"{item['id']} 疑问句金标 external_claim=false"
        assert "?" not in item["query"] and "？" not in item["query"], (
            f"{item['id']} 为「无疑问号」族但题面带问号：{item['query']}"
        )
        if item["subtype"] in ("inventory", "recall"):
            assert item["expected_strategy_gates_closed"] == "recall", item["id"]
            assert item["expected_strategy_gates_open"] == "recall", item["id"]
        else:
            assert item["expected_strategy_gates_closed"] in {"verify", "web"}, item["id"]
    # 回顾型需 history 非空；盘点型不受 history 约束（ADR-025）
    assert all(item["history_nonempty"] is True for item in by_subtype["recall"])
    assert all(item["history_nonempty"] is False for item in by_subtype["inventory"])


def test_explicit_directive_two_subtypes(samples: list[dict[str, Any]]) -> None:
    """显式指令两族齐备：记忆指令 / 创作指令各 ≥4 条，期望 direct。"""
    directives = [item for item in samples if item["category"] == "explicit_directive"]
    memory = [item for item in directives if item["subtype"] == "memory"]
    creative = [item for item in directives if item["subtype"] == "creative"]
    assert len(memory) >= 4, f"记忆指令不足 4 条：{len(memory)}"
    assert len(creative) >= 4, f"创作指令不足 4 条：{len(creative)}"
    for item in directives:
        assert item["has_request"] is True, item["id"]
        assert item["expected_strategy_gates_closed"] == "direct", item["id"]
        assert item["expected_strategy_gates_open"] == "direct", item["id"]


def test_unique_ids_and_queries(samples: list[dict[str, Any]]) -> None:
    """样本 id 与题面均唯一（防重复计数与金标串扰）。"""
    ids = [item["id"] for item in samples]
    queries = [item["query"] for item in samples]
    assert len(set(ids)) == len(ids), f"id 重复：{[k for k, v in Counter(ids).items() if v > 1]}"
    assert len(set(queries)) == len(queries), (
        f"题面重复：{[k for k, v in Counter(queries).items() if v > 1]}"
    )


def test_meta_self_audit_matches_samples(dataset: dict[str, Any]) -> None:
    """meta 自审段（类别计数/子类计数/金标分布）与样本逐条重算一致。"""
    samples = dataset["samples"]
    meta = dataset["meta"]

    assert meta["category_order"] == list(REQUIRED_CATEGORIES)
    assert meta["inventory_literals_11"] == list(INVENTORY_LITERALS_11)

    computed_categories = dict(Counter(item["category"] for item in samples))
    assert meta["category_counts"] == computed_categories, "category_counts 与样本不一致"

    computed_subtypes = {
        f"{category}:{subtype}": count
        for (category, subtype), count in Counter(
            (item["category"], item["subtype"])
            for item in samples
            if item["subtype"] is not None
        ).items()
    }
    assert meta["subtype_counts"] == computed_subtypes, "subtype_counts 与样本不一致"

    computed_gold = {
        "total": len(samples),
        "has_request_false": sum(1 for item in samples if not item["has_request"]),
        "has_request_true": sum(1 for item in samples if item["has_request"]),
        "external_claim_true_total": sum(1 for item in samples if item["external_claim"]),
        "statement_samples_has_request_false": sum(
            1 for item in samples if not item["has_request"]
        ),
        "candidate_statement_samples": sum(
            1 for item in samples if not item["has_request"] and item["external_claim"]
        ),
        "expected_strategy_gates_closed": dict(
            Counter(item["expected_strategy_gates_closed"] for item in samples)
        ),
        "expected_strategy_gates_open": dict(
            Counter(item["expected_strategy_gates_open"] for item in samples)
        ),
    }
    assert meta["gold_distribution"] == computed_gold, "gold_distribution 与样本不一致"


def test_dataset_not_wired_into_app_prompts_or_scripts() -> None:
    """污染防护：数据集标识符不被 app 代码/提示词/运维脚本消费（题面禁入提示词/热门池）。

    只锁「数据集文件/标识符未被注入运行链路」；样本字面与既有判例（PRD 示例/
    type_rules 判例）的既定重合见 meta.pollution_guard 如实注记。
    """
    needles = ("statement_zoo", "statement-zoo")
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
    assert not hits, f"数据集标识符被运行链路引用（污染防护违规）：{hits}"
