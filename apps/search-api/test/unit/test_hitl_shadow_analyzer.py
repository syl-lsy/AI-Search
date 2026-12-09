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


def test_probe_zones_three_band_distribution(tmp_path: Path) -> None:
    """REQ-073/A59：探针行携带 zones 键 → 三段分布三计数 + 反事实弹窗率 + ladder 漏斗。"""
    module = _load_module()
    rows = [
        {
            "question": "a",
            "verdict": "has_hit",
            "subqueries": [],
            "zones": {
                "zone": "pure",
                "zone_before": "pure",
                "score": 0.96,
                "ladder": {"step1": "off", "step2": "off"},
            },
        },
        {
            "question": "b",
            "verdict": "has_hit",
            "subqueries": [],
            "zones": {
                "zone": "gray",
                "zone_before": "gray",
                "score": 0.85,
                "ladder": {"step1": "miss", "step2": "stayed"},
            },
        },
        {
            "question": "c",
            "verdict": "no_hit",
            "subqueries": [],
            "zones": {
                "zone": "no_hit",
                "zone_before": "low",
                "score": 0.3,
                "ladder": {"step1": "miss", "step2": "dropped"},
            },
        },
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(path)
    zs = result["zones"]
    assert zs["n_zones"] == 3
    assert zs["zone_counts"] == {"pure": 1, "gray": 1, "no_hit": 1}
    # 反事实弹窗率 =（gray + low）/ gated = 1/3（pure/no_hit 不计分子）
    assert zs["counterfactual_popup_rate"] == pytest.approx(1 / 3)
    assert zs["ladder_step2"] == {"off": 1, "stayed": 1, "dropped": 1}


def test_probe_zones_absent_reports_zero_samples(tmp_path: Path) -> None:
    """存量行无 zones 键 → 分区面 0 样本不猜。"""
    module = _load_module()
    rows = [{"question": "a", "verdict": "has_hit", "subqueries": []}]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(path)
    assert result["zones"]["n_zones"] == 0
    assert result["zones"]["counterfactual_popup_rate"] is None


def test_probe_zones_pure_with_nonpure_subqueries_ratio(tmp_path: Path) -> None:
    """P2-11（评审 P2 末条）：输出「pure 轮内含 low/empty 子题」占比——保守聚合
    （全部子题 pure 才直答）下，历史 pure 行若含非 pure 子题即为旧「一通全通」样本。"""
    module = _load_module()
    rows = [
        {
            "question": "a",
            "verdict": "has_hit",
            "subqueries": [{"zone": "pure"}, {"zone": "pure"}],
            "zones": {"zone": "pure", "zone_before": "pure", "score": 0.97},
        },
        {
            "question": "b",
            "verdict": "has_hit",
            "subqueries": [{"zone": "pure"}, {"zone": "low"}],
            "zones": {"zone": "pure", "zone_before": "pure", "score": 0.99},
        },
        {
            "question": "c",  # 子题有空子问题（无 zone 键）也算非 pure
            "verdict": "has_hit",
            "subqueries": [{"zone": "pure"}, {"query_index": 1}],
            "zones": {"zone": "pure", "zone_before": "pure", "score": 0.96},
        },
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(path)
    zs = result["zones"]
    assert zs["pure_rounds"] == 3
    assert zs["pure_rounds_checked"] == 3
    assert zs["pure_rounds_with_nonpure"] == 2
    assert zs["pure_rounds_with_nonpure_ratio"] == pytest.approx(2 / 3)


def test_probe_zones_ladder_ms_dist_and_legacy_pure_without_subs(tmp_path: Path) -> None:
    """P2-8/P2-11：ladder_ms 分位输出；历史行无子题分（存量形态）单独计数不猜。"""
    module = _load_module()
    rows = [
        {
            "question": "a",
            "verdict": "has_hit",
            "subqueries": [],
            "zones": {
                "zone": "gray",
                "zone_before": "gray",
                "score": 0.85,
                "ladder": {"step1": "miss", "step2": "stayed"},
                "ladder_ms": 42,
            },
        },
        {
            "question": "b",
            "verdict": "has_hit",
            "subqueries": [],
            "zones": {"zone": "pure", "zone_before": "pure", "score": 0.96},
        },
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(path)
    zs = result["zones"]
    assert zs["ladder_ms_dist"]["n"] == 1
    assert zs["ladder_ms_dist"]["p50"] == 42
    assert zs["pure_rounds_checked"] == 0
    assert zs["pure_rounds_legacy_no_subs"] == 1
    assert zs["pure_rounds_with_nonpure_ratio"] is None


def test_probe_zones_popup_rate_split_by_gate(tmp_path: Path) -> None:
    """P3 微修复：反事实弹窗率按 `gate` 分列（shadow 反事实行 / triggered 实际行
    不混算；存量无 gate 键行归 unknown 桶）。"""
    module = _load_module()
    rows = [
        {
            "question": "s",
            "verdict": "has_hit",
            "gate": "shadow",
            "zones": {"zone": "gray", "zone_before": "gray", "score": 0.85},
        },
        {
            "question": "t1",
            "verdict": "has_hit",
            "gate": "triggered",
            "zones": {"zone": "pure", "zone_before": "pure", "score": 0.96},
        },
        {
            "question": "t2",
            "verdict": "has_hit",
            "gate": "triggered",
            "zones": {"zone": "low", "zone_before": "low", "score": 0.4},
        },
        {
            "question": "legacy",
            "verdict": "has_hit",
            "zones": {"zone": "gray", "zone_before": "gray", "score": 0.82},
        },
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    zs = module.analyze_probe_jsonl(path)["zones"]
    by_gate = zs["counterfactual_popup_rate_by_gate"]
    assert by_gate["shadow"] == {"gated": 1, "popup": 1, "rate": 1.0}
    assert by_gate["triggered"] == {"gated": 2, "popup": 1, "rate": pytest.approx(0.5)}
    assert by_gate["unknown"] == {"gated": 1, "popup": 1, "rate": 1.0}
    # 混合口径保留（历史对照）：3/4
    assert zs["counterfactual_popup_rate"] == pytest.approx(0.75)


def test_render_includes_gray_min_calibration_prerequisite() -> None:
    """P2-11（P2-3 + v1.66 双轴）：enforce 翻键前 gray_min / vector_pure_min 必须
    随 pure_kb_min 一起按分位校准——报告注记在位（不沉默）。"""
    module = _load_module()
    text = module.render(
        {
            "source": "db",
            "totals": {"gated_rounds": 0},
            "zones": {
                "n_zones": 0,
                "zone_counts": {},
                "zone_before_counts": {},
                "ladder_step1": {},
                "ladder_step2": {},
                "counterfactual_popup_rate": None,
                "pure_rounds": 0,
                "pure_rounds_checked": 0,
                "pure_rounds_with_nonpure": 0,
                "pure_rounds_with_nonpure_ratio": None,
                "pure_rounds_legacy_no_subs": 0,
                "ladder_ms_dist": {},
            },
        }
    )
    assert "gray_min" in text and "校准" in text
    assert "vector_pure_min" in text
    # v1.66 双形态分述：gray≥pure 时该键不参与首轮分区（不得只写单形态口径）
    assert "gray≥pure" in text
    assert "不参与首轮分区" in text


def test_probe_zones_override_recomputes_zone_before(tmp_path: Path) -> None:
    """--pure-min/--gray-min（+--vector-pure-min）覆盖：zone_before 由 score 离线
    重算（阶梯结果不可重算）；row 级无子题样本且 score < pure 线时判定不依赖向量腿。"""
    module = _load_module()
    rows = [
        {
            "question": "a",
            "verdict": "has_hit",
            "subqueries": [],
            "zones": {
                "zone": "gray",
                "zone_before": "pure",  # 旧阈值下 pure
                "score": 0.86,
                "ladder": {"step1": "miss", "step2": "off"},
            },
        }
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    # 用更高 pure 阈值 0.95 + gray 0.80 重算：score 0.86 → gray（原记录 pure 被覆盖）
    result = module.analyze_probe_jsonl(
        path,
        zone_pure_min=0.95,
        zone_gray_min=0.80,
        zone_vector_pure_min=0.70,
    )
    assert result["zones"]["zone_before_counts"] == {"gray": 1}
    assert result["zones"]["recomputed_with"] == {
        "pure_kb_min": 0.95,
        "gray_min": 0.80,
        "vector_pure_min": 0.70,
        "vector_pure_min_source": "cli_explicit",
    }


def test_probe_zones_override_dual_axis_per_subquery_conservative(tmp_path: Path) -> None:
    """v1.66 双轴重算：优先逐子题（top1_score/top1_vector_sim）重算，再按保守聚合
    得轮级 zone_before——达 pure 线但向量不足的子题→gray，整轮→gray。"""
    module = _load_module()
    rows = [
        {
            "question": "dual",
            "verdict": "has_hit",
            "subqueries": [
                {"top1_score": 0.50, "top1_vector_sim": 0.75},  # 双轴齐 → pure
                {"top1_score": 0.50, "top1_vector_sim": 0.60},  # 达线向量不足 → gray
            ],
            "zones": {"zone": "gray", "zone_before": "pure", "score": 0.90},
        }
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(
        path,
        zone_pure_min=0.42,
        zone_gray_min=0.80,
        zone_vector_pure_min=0.70,
    )
    assert result["zones"]["zone_before_counts"] == {"gray": 1}
    assert result["zones"]["recomputed_rounds"] == 1
    assert result["zones"]["unrecomputable_rounds"] == 0


def test_probe_zones_override_dual_axis_missing_vector_not_guessed(tmp_path: Path) -> None:
    """无向量腿样本的子题在 pure 线上方 → 不猜（该轮不入重算分布、单列
    unrecomputable_rounds）；同为 pure 线下方（gray 可判）→ 可重算。"""
    module = _load_module()
    rows = [
        {
            "question": "gap",
            "verdict": "has_hit",
            "subqueries": [{"top1_score": 0.50}],  # 达 pure 线但无向量分 → 不猜
            "zones": {"zone": "gray", "zone_before": "pure", "score": 0.50},
        },
        {
            "question": "below",
            "verdict": "has_hit",
            "subqueries": [{"top1_score": 0.30}],  # < pure 线 → low 不依赖向量腿
            "zones": {"zone": "low", "zone_before": "low", "score": 0.30},
        },
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(
        path,
        zone_pure_min=0.42,
        zone_gray_min=0.80,
        zone_vector_pure_min=0.70,
    )
    # gap 轮不入重算分布（不猜）、below 轮 low 可重算
    assert result["zones"]["zone_before_counts"] == {"low": 1}
    assert result["zones"]["recomputed_rounds"] == 1
    assert result["zones"]["unrecomputable_rounds"] == 1


def test_probe_zones_override_default_vector_gate_when_no_snapshot(tmp_path: Path) -> None:
    """未显式传 vector_pure_min 且行内无快照：回落 CLI 缺省 0.70（双轴恒在，
    不做缺键退单轴）——达 pure 线但无向量样本 → 不猜（不可重算）。"""
    module = _load_module()
    rows = [
        {
            "question": "legacy",
            "verdict": "has_hit",
            "subqueries": [{"top1_score": 0.96}],
            "zones": {"zone": "gray", "zone_before": "low", "score": 0.96},
        }
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(path, zone_pure_min=0.95, zone_gray_min=0.80)
    assert result["zones"]["zone_before_counts"] == {}
    assert result["zones"]["unrecomputable_rounds"] == 1
    assert result["zones"]["recomputed_with"] == {
        "pure_kb_min": 0.95,
        "gray_min": 0.80,
        "vector_pure_min": None,
        "vector_pure_min_source": "cli_default",
    }


def test_probe_zones_override_uses_row_snapshot_vector_gate(tmp_path: Path) -> None:
    """未显式传 `--vector-pure-min`：优先消费行内 `zones.vector_pure_min` 快照——
    快照 0.60 下向量 0.65 → pure；回落缺省 0.70 则会误判 gray。"""
    module = _load_module()
    rows = [
        {
            "question": "snap",
            "verdict": "has_hit",
            "subqueries": [{"top1_score": 0.50, "top1_vector_sim": 0.65}],
            "zones": {
                "zone": "gray",
                "zone_before": "gray",
                "score": 0.50,
                "vector_pure_min": 0.60,
            },
        }
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(path, zone_pure_min=0.42, zone_gray_min=0.80)
    assert result["zones"]["zone_before_counts"] == {"pure": 1}
    assert result["zones"]["recomputed_with"]["vector_pure_min"] is None
    assert result["zones"]["recomputed_with"]["vector_pure_min_source"] == "row_snapshot"


def test_probe_zones_override_explicit_vector_gate_beats_snapshot(tmp_path: Path) -> None:
    """显式 `--vector-pure-min` 优先于行内快照（快照 0.60 / 显式 0.70，向量 0.65
    → gray）；`recomputed_with` 标注 cli_explicit。"""
    module = _load_module()
    rows = [
        {
            "question": "snap2",
            "verdict": "has_hit",
            "subqueries": [{"top1_score": 0.50, "top1_vector_sim": 0.65}],
            "zones": {
                "zone": "pure",
                "zone_before": "pure",
                "score": 0.50,
                "vector_pure_min": 0.60,
            },
        }
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(
        path,
        zone_pure_min=0.42,
        zone_gray_min=0.80,
        zone_vector_pure_min=0.70,
    )
    assert result["zones"]["zone_before_counts"] == {"gray": 1}
    assert result["zones"]["recomputed_with"]["vector_pure_min"] == 0.70
    assert result["zones"]["recomputed_with"]["vector_pure_min_source"] == "cli_explicit"


def test_probe_zones_override_vector_bool_not_guessed(tmp_path: Path) -> None:
    """向量腿为布尔形态（`float(True)==1.0` 会误判 pure）——离线「不猜」更诚实：
    该轮按不可重算处理（app `_vector_confirms_pure` 对 bool 也拒认）。"""
    module = _load_module()
    rows = [
        {
            "question": "bool",
            "verdict": "has_hit",
            "subqueries": [{"top1_score": 0.50, "top1_vector_sim": True}],
            "zones": {
                "zone": "gray",
                "zone_before": "gray",
                "score": 0.50,
                "vector_pure_min": 0.60,
            },
        }
    ]
    path = tmp_path / "probe.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    result = module.analyze_probe_jsonl(path, zone_pure_min=0.42, zone_gray_min=0.80)
    assert result["zones"]["zone_before_counts"] == {}
    assert result["zones"]["unrecomputable_rounds"] == 1


def test_cli_unit_interval_validation() -> None:
    """CLI 三键值域校验：仅 (0,1] 且有限——0/负/>1/nan/inf 一律报错退出。"""
    import argparse

    module = _load_module()
    for raw in ("0", "0.0", "-0.1", "1.01", "nan", "inf", "-inf", "abc"):
        with pytest.raises(argparse.ArgumentTypeError):
            module._unit_interval(raw)
    assert module._unit_interval("0.42") == pytest.approx(0.42)
    assert module._unit_interval("1") == pytest.approx(1.0)


def test_render_warns_when_unrecomputable_ratio_high() -> None:
    """不可重算轮占比 >30% → 输出显式提示（重算分布不代表全体达线轮）。"""
    module = _load_module()
    high = module.render(
        {
            "source": "db",
            "totals": {"gated_rounds": 2},
            "zones": {
                "n_zones": 2,
                "zone_counts": {"gray": 1},
                "zone_before_counts": {"low": 1},
                "ladder_step1": {},
                "ladder_step2": {},
                "counterfactual_popup_rate": None,
                "pure_rounds": 0,
                "pure_rounds_checked": 0,
                "pure_rounds_with_nonpure": 0,
                "pure_rounds_with_nonpure_ratio": None,
                "pure_rounds_legacy_no_subs": 0,
                "ladder_ms_dist": {},
                "recomputed_rounds": 1,
                "unrecomputable_rounds": 1,
            },
        }
    )
    assert "不代表全体达线轮" in high
    low = module.render(
        {
            "source": "db",
            "totals": {"gated_rounds": 10},
            "zones": {
                "n_zones": 10,
                "zone_counts": {"low": 10},
                "zone_before_counts": {"low": 10},
                "ladder_step1": {},
                "ladder_step2": {},
                "counterfactual_popup_rate": None,
                "pure_rounds": 0,
                "pure_rounds_checked": 0,
                "pure_rounds_with_nonpure": 0,
                "pure_rounds_with_nonpure_ratio": None,
                "pure_rounds_legacy_no_subs": 0,
                "ladder_ms_dist": {},
                "recomputed_rounds": 9,
                "unrecomputable_rounds": 1,
            },
        }
    )
    assert "不代表全体达线轮" not in low
