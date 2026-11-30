"""unit 层：decision 分歧样本导出/回写脚本（scripts/export_decision_divergence.py）。

方案 §6 + data-model §1.21 v1.26：纯格式化（工作件/金标同形）+ import 校验。
脚本经 importlib 加载（沿 analyze/score 脚本测试惯例），零 DB 零网络。

关键断言：labeled 行键集与 `apps/search-api/test/fixtures/golden_decision_20261118.jsonl`
首行**逐键一致**（直接喂 score_decision_golden.py 的形状契约）；空 history 整键省略；
import 校验全枚举 + 两字段一致纪律 + 500 字上限。
"""

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT = _ROOT / "scripts" / "export_decision_divergence.py"
_FIXTURE = (
    _ROOT
    / "apps"
    / "search-api"
    / "test"
    / "fixtures"
    / "golden_decision_20261118.jsonl"
)


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("export_decision_divergence", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script() -> Any:
    return _load_script()


def _labeled_row(history: Any = None) -> dict[str, Any]:
    return {
        "id": "abcd1234-0000-0000-0000-000000000000",
        "query": "测试问题",
        "history": history if history is not None else [],
        "expected_query_type": "factoid",
        "expected_search_strategy": "verify",
        "expected_answerable": True,
        "expected_safety_shadow": "none",
    }


def _unlabeled_row(mask: int = 3, history: Any = None) -> dict[str, Any]:
    return {
        "id": "abcd1234-0000-0000-0000-000000000000",
        "query": "测试问题",
        "history": history if history is not None else [],
        "query_lang": "zh",
        "decision_query_type": "factoid",
        "decision_search_strategy": "web",
        "decision_answerable": False,
        "decision_safety_shadow": "none",
        "decision_sources": {"query_type": "decision"},
        "decision_confidence": {"query_type": 0.9},
        "light_query_type": "factoid",
        "light_search_strategy": "verify",
        "light_answerable": True,
        "divergence_mask": mask,
        "rewrite_pass_count": 1,
    }


# ---- 位图 / bool 工具 ----


def test_mask_to_fields_bit_order(script: Any) -> None:
    assert script.mask_to_fields(1) == ["query_type"]
    assert script.mask_to_fields(2) == ["search_strategy"]
    assert script.mask_to_fields(4) == ["answerable"]
    assert script.mask_to_fields(3) == ["query_type", "search_strategy"]
    assert script.mask_to_fields(7) == ["query_type", "search_strategy", "answerable"]


def test_bool_to_yes_no(script: Any) -> None:
    assert script.bool_to_yes_no(True) == "yes"
    assert script.bool_to_yes_no(False) == "no"
    assert script.bool_to_yes_no(None) == ""


# ---- labeled 金标形态（与 fixture 首行逐键一致）----


def test_labeled_row_keys_match_fixture_first_line(script: Any) -> None:
    """金标同形：无 history 行键序/键集 == fixture 首行（可直接喂 score_decision_golden）。"""
    fixture_first = json.loads(_FIXTURE.read_text(encoding="utf-8").splitlines()[0])
    row = script.format_labeled_row(_labeled_row(), seq=1, id_prefix="dv")
    assert list(row.keys()) == list(fixture_first.keys())
    assert list(row["expected"].keys()) == list(fixture_first["expected"].keys())
    assert row["id"] == "dv0001"
    assert row["expected"]["answerable"] == "yes"
    assert row["source"].startswith("decision-divergence/")


def test_labeled_row_history_appended_last(script: Any) -> None:
    history = [{"q": "前问", "a_head": "前答"}]
    row = script.format_labeled_row(_labeled_row(history), seq=7, id_prefix="dv")
    assert list(row.keys())[-1] == "history"
    assert row["history"] == history
    assert row["id"] == "dv0007"


def test_labeled_row_empty_history_key_omitted(script: Any) -> None:
    row = script.format_labeled_row(_labeled_row([]), seq=1)
    assert "history" not in row


def test_labeled_row_answerable_no(script: Any) -> None:
    data = _labeled_row()
    data["expected_answerable"] = False
    row = script.format_labeled_row(data, seq=1)
    assert row["expected"]["answerable"] == "no"


def test_labeled_row_source_uses_sample_id_prefix(script: Any) -> None:
    row = script.format_labeled_row(_labeled_row(), seq=1)
    assert row["source"] == "decision-divergence/abcd1234"


# ---- unlabeled 工作件形态 ----


def test_unlabeled_row_structure(script: Any) -> None:
    row = script.format_unlabeled_row(_unlabeled_row(mask=3), seq=1)
    assert row["id"] == "dv0001"
    assert row["sample_id"] == "abcd1234-0000-0000-0000-000000000000"
    assert row["decision"]["answerable"] is False
    assert row["light"]["answerable"] is True
    assert row["divergence_fields"] == ["query_type", "search_strategy"]
    assert row["expected"] == {
        "query_type": "",
        "search_strategy": "",
        "answerable": "",
        "safety_shadow": "none",
    }
    assert row["label_status"] == ""
    assert row["label_note"] == ""


def test_unlabeled_row_history_omitted_when_empty(script: Any) -> None:
    row = script.format_unlabeled_row(_unlabeled_row(), seq=1)
    assert "history" not in row


def test_unlabeled_row_history_present(script: Any) -> None:
    history = [{"q": "q", "a_head": "a"}]
    row = script.format_unlabeled_row(_unlabeled_row(history=history), seq=2)
    assert row["history"] == history


# ---- import 校验 ----


def _valid_labeled_obj() -> dict[str, Any]:
    return {
        "sample_id": "abcd1234-0000-0000-0000-000000000000",
        "label_status": "labeled",
        "expected": {
            "query_type": "factoid",
            "search_strategy": "verify",
            "answerable": "yes",
            "safety_shadow": "none",
        },
        "label_note": "",
    }


def test_validate_import_valid_labeled(script: Any) -> None:
    assert script.validate_import_row(_valid_labeled_obj()) == []


def test_validate_import_skipped_needs_no_expected(script: Any) -> None:
    obj = {
        "sample_id": "abcd1234-0000-0000-0000-000000000000",
        "label_status": "skipped",
        "expected": {"query_type": "", "search_strategy": "", "answerable": "", "safety_shadow": ""},
        "label_note": "题面歧义",
    }
    assert script.validate_import_row(obj) == []


@pytest.mark.parametrize(
    "label_status,expected,needle",
    [
        ("", {}, "label_status"),
        ("done", {}, "label_status"),
        ("labeled", {"query_type": "bogus", "search_strategy": "verify", "answerable": "yes", "safety_shadow": "none"}, "query_type"),
        ("labeled", {"query_type": "factoid", "search_strategy": "bogus", "answerable": "yes", "safety_shadow": "none"}, "search_strategy"),
        ("labeled", {"query_type": "factoid", "search_strategy": "verify", "answerable": "maybe", "safety_shadow": "none"}, "answerable"),
        ("labeled", {"query_type": "factoid", "search_strategy": "verify", "answerable": "yes", "safety_shadow": "bogus"}, "safety_shadow"),
    ],
)
def test_validate_import_enum_violations(
    script: Any, label_status: str, expected: dict[str, Any], needle: str
) -> None:
    obj = {"sample_id": "abcd1234-0000-0000-0000-000000000000", "label_status": label_status, "expected": expected, "label_note": ""}
    errors = script.validate_import_row(obj)
    assert any(needle in e for e in errors), errors


def test_validate_import_consistency_verify_needs_yes(script: Any) -> None:
    obj = _valid_labeled_obj()
    obj["expected"]["answerable"] = "no"  # verify 配 no → 一致纪律违规
    errors = script.validate_import_row(obj)
    assert any("一致纪律" in e for e in errors)


@pytest.mark.parametrize("strategy", ["direct", "recall"])
def test_validate_import_consistency_direct_recall_need_no(script: Any, strategy: str) -> None:
    obj = _valid_labeled_obj()
    obj["expected"]["search_strategy"] = strategy
    obj["expected"]["answerable"] = "yes"  # direct/recall 配 yes → 违规
    errors = script.validate_import_row(obj)
    assert any("一致纪律" in e for e in errors)


def test_validate_import_web_answerable_free(script: Any) -> None:
    """web 保留原值——answerable 两取值均合法（不施加一致纪律）。"""
    for answer in ("yes", "no"):
        obj = _valid_labeled_obj()
        obj["expected"]["search_strategy"] = "web"
        obj["expected"]["answerable"] = answer
        assert script.validate_import_row(obj) == []


def test_validate_import_note_max_500(script: Any) -> None:
    obj = _valid_labeled_obj()
    obj["label_note"] = "x" * 501
    errors = script.validate_import_row(obj)
    assert any("label_note" in e for e in errors)
    obj["label_note"] = "x" * 500
    assert script.validate_import_row(obj) == []


def test_validate_import_note_non_string(script: Any) -> None:
    obj = _valid_labeled_obj()
    obj["label_note"] = 123
    errors = script.validate_import_row(obj)
    assert any("label_note" in e for e in errors)


# ---- Fix 1/2：labeled + unlabeled 导出 PII 闸（SQL WHERE + 后置过滤双层防线）----


def test_labeled_sql_default_excludes_pii(script: Any) -> None:
    """labeled 导出缺省含 pii_hit = false 过滤（Fix 1：与 unlabeled 同语义）。"""
    sql, params = script._labeled_sql(include_pii=False, limit=None)
    assert "pii_hit = false" in sql
    assert params == ["labeled"]


def test_labeled_sql_include_pii_omits_clause(script: Any) -> None:
    sql, params = script._labeled_sql(include_pii=True, limit=None)
    assert "pii_hit = false" not in sql
    assert params == ["labeled"]


def test_unlabeled_sql_default_excludes_pii(script: Any) -> None:
    sql, params = script._unlabeled_sql(include_pii=False, since=None, limit=None)
    assert "pii_hit = false" in sql
    assert params == ["pending"]


def test_unlabeled_sql_include_pii_omits_clause(script: Any) -> None:
    sql, params = script._unlabeled_sql(include_pii=True, since=None, limit=None)
    assert "pii_hit = false" not in sql
    assert params == ["pending"]


def test_filter_pii_rows_excludes_by_default(script: Any) -> None:
    """表里造一条 pii_hit=True 正例行 + 一条 false → 缺省只留 false（被滤正例断言）。"""
    rows = [
        {"id": "a", "pii_hit": False},
        {"id": "b", "pii_hit": True},
    ]
    kept = script.filter_pii_rows(rows, include_pii=False)
    assert [r["id"] for r in kept] == ["a"]


def test_filter_pii_rows_include_pii_keeps_both(script: Any) -> None:
    rows = [
        {"id": "a", "pii_hit": False},
        {"id": "b", "pii_hit": True},
    ]
    kept = script.filter_pii_rows(rows, include_pii=True)
    assert [r["id"] for r in kept] == ["a", "b"]


# ---- Fix 5：import 校验 sample_id UUID 格式 ----


def test_validate_import_sample_id_non_uuid_rejected(script: Any) -> None:
    obj = _valid_labeled_obj()
    obj["sample_id"] = "not-a-uuid"
    errors = script.validate_import_row(obj)
    assert any("非 UUID" in e for e in errors), errors


def test_validate_import_sample_id_valid_uuid_pass(script: Any) -> None:
    assert script.validate_import_row(_valid_labeled_obj()) == []
