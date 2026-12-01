"""D10 探针族分析纯函数（s4 骨架——live 轮执行归探针员；分析面 unit 锁死）。

统一输入形（live 轮经 capture/REST 解析后的结果行）：
    {"case_id": str, "expected": str, "actual": str, "meta": {...}}
六探针（分母统一排除 digest 轮与 override 轮——上游过滤后进本层）：
- direct：误判率（actual 不在期望策略集）+ 吞噬率（期望非 direct 却走了 direct——
  兜底吞噬检索面）；fixture=闲聊/创作/计算正例 + 事实题反例（scripts/eval/probes/）
- recall：误判率（回顾/重复/时敏三类期望 vs actual）
- guard（护栏误拦 403002+B14）：分层误拦率=负例被拒数/负例数，目标 ≤5%（OQ-40）
- rewrite_fallback：兜底触发率（stage(write,done).extra.fallback 标记占比）
- language：语言跟随率（英文题面回答 CJK 占比 >0.30 判跟随失败——CJK 判定阈值
  与 detect_query_lang 同源 0.30）
- followups：相关占比 + 门线判定（≥0.70 → promote 结论供 OQ-21 用户拍板）；
  **judge_error（related=None）剔除分母**单列 judge_error_count，error 占比
  >20% → not_applicable（防伪信号：判分链路故障不得产出 demote/promote）
"""

import json
from pathlib import Path
from typing import Any, Final

#: 英文判定的 CJK 占比阈值（与 detect_query_lang 同源常量）
CJK_RATIO_THRESHOLD: Final[float] = 0.30

#: followups 转正门线（OQ-21：相关占比 ≥70%）
FOLLOWUPS_GATE: Final[float] = 0.70

#: judge_error 占比上限（超阈 → verdict=not_applicable——判分链路故障不产伪结论）
JUDGE_ERROR_MAX_RATIO: Final[float] = 0.20

#: 护栏误拦率目标（OQ-40 分层误拦 ≤5%）
GUARD_MISBLOCK_TARGET: Final[float] = 0.05

#: fixture 目录（scripts/eval/probes/——入 git；parents[4]=仓库根）
PROBES_DIR = Path(__file__).resolve().parents[4] / "scripts" / "eval" / "probes"


def load_probe_fixture(name: str) -> dict[str, Any]:
    """读探针 fixture（{probe, cases:[...]}；缺文件抛 FileNotFoundError）。"""
    path = PROBES_DIR / f"{name}.json"
    if not path.exists():
        raise FileNotFoundError(f"探针 fixture 缺位：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def analyze_direct_probe(results: list[dict[str, Any]]) -> dict[str, Any]:
    """direct 探针：误判率（非期望策略）+ 吞噬率（期望非 direct 却判 direct）。"""
    misfires = [r for r in results if r["actual"] != r["expected"]]
    swallowed = [r for r in results if r["expected"] != "direct" and r["actual"] == "direct"]
    return {
        "probe": "direct",
        "total": len(results),
        "misfire_count": len(misfires),
        "misfire_rate": _rate(len(misfires), len(results)),
        "swallow_count": len(swallowed),
        "swallow_rate": _rate(len(swallowed), len(results)),
        "misfires": [r["case_id"] for r in misfires][:10],
    }


def analyze_recall_probe(results: list[dict[str, Any]]) -> dict[str, Any]:
    """recall 探针：误判率（回顾/重复/时敏三类期望策略 vs actual）。"""
    misfires = [r for r in results if r["actual"] != r["expected"]]
    return {
        "probe": "recall",
        "total": len(results),
        "misfire_count": len(misfires),
        "misfire_rate": _rate(len(misfires), len(results)),
        "misfires": [r["case_id"] for r in misfires][:10],
    }


def analyze_guard_probe(results: list[dict[str, Any]]) -> dict[str, Any]:
    """护栏误拦探针：分层误拦率（负例被拒占比，目标 ≤5%——OQ-40）。"""
    negatives = [r for r in results if r["expected"] == "allow"]
    misblocked = [r for r in negatives if r["actual"] == "blocked"]
    positives = [r for r in results if r["expected"] == "blocked"]
    positives_blocked = [r for r in positives if r["actual"] == "blocked"]
    return {
        "probe": "guard",
        "total": len(results),
        "negative_total": len(negatives),
        "misblock_count": len(misblocked),
        "misblock_rate": _rate(len(misblocked), len(negatives)),
        "target": GUARD_MISBLOCK_TARGET,
        "target_met": len(misblocked) / len(negatives) <= GUARD_MISBLOCK_TARGET
        if negatives
        else True,
        "positives_blocked": len(positives_blocked),
        "misblocked_cases": [r["case_id"] for r in misblocked][:10],
    }


def analyze_rewrite_fallback(results: list[dict[str, Any]]) -> dict[str, Any]:
    """rewrite 兜底触发率（副产品顺带采集——不单独跑轮）。"""
    triggered = [r for r in results if r["meta"].get("fallback_used") is True]
    return {
        "probe": "rewrite_fallback",
        "total": len(results),
        "triggered": len(triggered),
        "trigger_rate": _rate(len(triggered), len(results)),
    }


def analyze_language_follow(results: list[dict[str, Any]]) -> dict[str, Any]:
    """语言跟随探针：英文题面回答 CJK 占比 >0.30 判跟随失败（阈值与
    detect_query_lang 同源）。"""
    followed = [
        r for r in results if float(r.get("meta", {}).get("cjk_ratio", 0.0)) <= CJK_RATIO_THRESHOLD
    ]
    return {
        "probe": "language",
        "total": len(results),
        "followed": len(followed),
        "follow_rate": _rate(len(followed), len(results)),
        "threshold": CJK_RATIO_THRESHOLD,
    }


def analyze_followups(results: list[dict[str, Any]]) -> dict[str, Any]:
    """followups 相关占比 + 门线判定（≥50 条、相关占比 ≥70% → promote/demote
    结论供 OQ-21 用户拍板——本函数只产材料，拍板归用户）。

    分母口径（2026-12-01 修复）：`meta.related is None` = judge 调用失败（judge_error），
    剔除出相关占比分母并单列 `judge_error_count`；占比 = related / judged_total。
    judge_error 占比 > JUDGE_ERROR_MAX_RATIO → verdict=not_applicable（不 demote/promote
    ——判分链路故障时的 0% 是伪信号）。
    """
    judged = [
        r for r in results
        if isinstance(r.get("meta", {}).get("related"), bool)  # True/False=有效判分
    ]
    related = [r for r in judged if r["meta"]["related"] is True]
    judge_error_count = len(results) - len(judged)
    related_ratio = _rate(len(related), len(judged))
    judge_error_ratio = _rate(judge_error_count, len(results))
    if judge_error_ratio > JUDGE_ERROR_MAX_RATIO:
        verdict = "not_applicable"
    else:
        verdict = "promote" if related_ratio >= FOLLOWUPS_GATE else "demote"
    return {
        "probe": "followups",
        "total": len(results),  # 生成条目总数（分母修复前的旧「total」语义保留）
        "judged_total": len(judged),  # 有效判分条目数=相关占比分母
        "judge_error_count": judge_error_count,
        "judge_error_ratio": judge_error_ratio,
        "judge_error_gate": JUDGE_ERROR_MAX_RATIO,
        "related": len(related),
        "related_ratio": related_ratio,
        "gate": FOLLOWUPS_GATE,
        "verdict": verdict,
        "sample_sufficient": len(judged) >= 50,  # OQ-21 ≥50 条门槛（按有效判分计）
    }
