"""unit 层：analyze_hitl_shadow.py probe-jsonl 分母排除 gate=override 行（api.md
v1.46 §7.2——判定依据=请求显式携带非 TopK，override 轮不进门不伪造门数据，其行
不进弹窗率/地板标定分母；db 源结构性天然排除——override 轮无 turn_approvals 行，
本文件只测 probe-jsonl 源的显式过滤）。

脚本在仓库根 scripts/（非 search-api 包成员）——经 importlib 按路径装载；
analyze_probe_jsonl 为纯 stdlib 实现（json），装载零网络零凭据。
"""

import importlib.util
import json
from pathlib import Path

import pytest

_MODULE_PATH = (
    Path(__file__).resolve().parents[4] / "scripts" / "analyze_hitl_shadow.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("analyze_hitl_shadow", _MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def test_probe_denominator_excludes_override_rows(tmp_path: Path) -> None:
    """gate=override 行不进 gated_rounds/has_hit/popup_rate 分母，计数入
    override_excluded；triggered 行分母照常。"""
    module = _load_module()
    rows = [
        {"question": "a", "verdict": "has_hit", "gate": "triggered", "subqueries": [{"top1_rerank_score": 0.7}]},
        {"question": "b", "verdict": "no_hit", "gate": "triggered", "subqueries": []},
        {"question": "c", "verdict": "has_hit", "gate": "override", "scope": "kb_only", "subqueries": []},
        {"question": "d", "verdict": "has_hit", "gate": "override", "scope": "both", "subqueries": []},
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(path)
    totals = result["totals"]
    assert totals["gated_rounds"] == 2  # override 两行剔除
    assert totals["has_hit_rounds"] == 1
    assert totals["popup_rate"] == pytest.approx(0.5)
    assert totals["override_excluded"] == 2
    # rerank 分布只吃未剔除行的 subqueries（override 行零贡献）
    assert result["rerank_top1_dist"]["n"] == 1


def test_probe_legacy_rows_without_gate_kept(tmp_path: Path) -> None:
    """存量探针行（无 gate 键——批次 0 形态）零剔除（向后兼容）。"""
    module = _load_module()
    rows = [
        {"question": "a", "verdict": "has_hit", "subqueries": []},
        {"question": "b", "verdict": "no_hit", "subqueries": []},
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(path)
    assert result["totals"]["gated_rounds"] == 2
    assert result["totals"]["override_excluded"] == 0
