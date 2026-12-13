"""B22 shadow 记录面标定与统计（只读；批次 5 收口·OQ-17 标定前置）。

用法（仓库根）：
  uv run --package search-api python scripts/analyze_hitl_shadow.py                  # db 运行态面
  双源支持：--source probe-jsonl --probe-path <path>（批次 0 探针面，非运行态）。
  zone_before 双轴离线重算（v1.66）：--pure-min 0.42 --gray-min 0.80
  --vector-pure-min 0.70（逐子题重算后保守聚合；缺向量样本的轮不猜、单列计数）。

- db 源=turn_approvals 运行态 shadow/no_hit 审计行（生产标定面；hitl.enabled 翻键后
  积累，数据积累后重跑同脚本即得正式判定输入）；
- probe-jsonl 源=批次 0 探针档（探针自持面——非运行态，标定结论只作初判参考并须
  显式标注）。

统计面：弹窗率（verdict=has_hit 占比）/ rerank top1 腿分布分位数 / 向量腿分布
（hits_summary[].top1_vector_sim——批次 5 清点确认该字段运行态未落行，可用即出数、
不可用如实报 0 样本）/ 判无轮清单与抽样证据包（≤--sample-limit 条；db 源附双通道
库面复查：chunk 总量/零向量计数/关键词 ILIKE 命中）。

SQL 纪律：全参数绑定（%s + jsonb_exists 函数式），零拼接零 f-string SQL。
凭据零打印。零写库（只 SELECT；可选 --json-out 落盘到参数指定路径）。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]


def _percentile(sorted_vals: list, q: float):
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


#: 向量必要门缺省（与 nacos-config §3 zones.vector_pure_min 种子同值）；
#: 未显式传 `--vector-pure-min` 时优先消费行内快照，快照缺失回落本值。
DEFAULT_VECTOR_PURE_MIN = 0.70

#: 不可重算轮占比提示阈值（>30% 时报告显式提示重算分布不代表全体达线轮）。
UNRECOMPUTABLE_WARN_RATIO = 0.30


def _unit_interval(raw: str) -> float:
    """argparse 类型：仅 (0,1] 且有限的数值（拒 nan/inf/0/负数/>1/非数值）。"""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"须为 (0,1] 数值：{raw!r}") from None
    if not math.isfinite(value) or not (0.0 < value <= 1.0):
        raise argparse.ArgumentTypeError(f"须为 (0,1] 有限数值：{raw!r}")
    return value


def _resolve_vector_pure_min(
    row: dict, explicit: float | None
) -> tuple[float, str]:
    """行级向量门解析 → (消费值, 来源)。

    显式 `--vector-pure-min` 优先（`cli_explicit`）；否则优先读该行
    `gate_payload.zones.vector_pure_min` 判定时消费值（`row_snapshot`）；
    快照缺失/非法回落 CLI 缺省 0.70（`cli_default`）。
    """
    if explicit is not None:
        return explicit, "cli_explicit"
    snap = row.get("vector_pure_min")
    if (
        isinstance(snap, (int, float))
        and not isinstance(snap, bool)
        and math.isfinite(float(snap))
        and 0.0 < float(snap) <= 1.0
    ):
        return float(snap), "row_snapshot"
    return DEFAULT_VECTOR_PURE_MIN, "cli_default"


def _source_label(sources: set[str], *, explicit: bool) -> str:
    if not sources:
        return "cli_explicit" if explicit else "cli_default"
    if len(sources) == 1:
        return next(iter(sources))
    return "mixed"


def _recompute_zone(
    score,
    pure_min: float,
    gray_min: float,
    *,
    vector_sim=None,
    vector_pure_min: float | None = None,
):
    """按阈值把单个子题/轮级分数重算为分区（离线重算——仅 zone_before 可重算，
    阶梯结果不可重算，如实注记）。None/非数=不猜（返回 None）。

    **v1.66 双轴**（与 app 侧 `kb_gate.zone_of` 判定序逐字对齐）：
    - `score ≥ pure_min` **∧** 向量腿在场、有限且 `≥ vector_pure_min` → `pure`；
    - `score ≥ pure_min` 但向量腿不足/缺分（None/NaN/INF=管道缺口）→ `gray`
      （达线向量不足，不确认 pure）；**向量腿缺样本（None）= 离线无证据 → 返回
      None 不猜**（与 NaN/INF 的「在场但非有限=管道缺口→gray」相区分）；
    - `score < pure_min` 且 `≥ gray_min` → `gray`（仅 gray<pure 时可达）；
    - rerank 非有限（NaN/INF）→ `low`（zone_of 同义防御）；其余 → `low`（rerank
      < pure 线，判定不依赖向量腿）。
    向量腿布尔形态：float(True)=1.0 会误判 pure → 该轮**返回 None 不猜**（app
    `_vector_confirms_pure` 对 bool 拒认；离线取更诚实的不可重算）。
    `vector_pure_min is None` = 纯函数单轴直调（生产 CLI 路径恒双轴——行内快照优先、
    缺失回落 0.70）。
    """
    if score is None:
        return None
    try:
        value = float(score)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return "low"  # 与 zone_of 非有限 rerank 防御同义
    if value >= pure_min:
        if vector_pure_min is None:
            return "pure"
        if vector_sim is None:
            return None  # 双轴下 pure 需向量证据；缺样本不猜
        if isinstance(vector_sim, bool):
            # bool 是 int 子类，float(True)=1.0 会误判 pure；app `_vector_confirms_pure`
            # 对 bool 亦拒认（→gray）。离线口径选「不猜」：脏数据不伪造 pure/gray，
            # 该轮按不可重算处理更诚实（占比提示见 UNRECOMPUTABLE_WARN_RATIO）。
            return None
        try:
            vsim = float(vector_sim)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(vsim):
            return "gray"  # 在场但非有限=管道缺口 → 不确认 pure（zone_of 同义）
        return "pure" if vsim >= vector_pure_min else "gray"
    if value >= gray_min:
        return "gray"
    return "low"


#: 轮级保守聚合（与 app 侧 `round_zone_of` 逐字对齐）：全部子题 pure 才 pure；
#: 含 gray→gray；其余→low；全空→no_hit。
_KNOWN_ZONES = ("pure", "gray", "low")


def _aggregate_round_zone(zones: list[str]) -> str:
    known = [zone for zone in zones if zone in _KNOWN_ZONES]
    if not known:
        return "no_hit"
    if len(known) == len(zones) and all(zone == "pure" for zone in known):
        return "pure"
    if "gray" in known:
        return "gray"
    return "low"


def _recompute_round_zone(
    row: dict,
    subs: Any,
    pure_min: float,
    gray_min: float,
    vector_pure_min: float | None,
) -> str | None:
    """单轮 zone_before 离线重算：**优先逐子题**（top1_score/top1_vector_sim）重算
    后按保守聚合；无子题分回退 row 级 score。任一必需证据缺失（含向量腿在 pure
    线上方缺样本）= None 不猜（调用方单列「不可重算」计数）。"""
    if isinstance(subs, list) and subs:
        sub_zones: list[str] = []
        for sub in subs:
            if not isinstance(sub, dict):
                return None
            if isinstance(sub.get("top_k_count"), int) and sub["top_k_count"] == 0:
                sub_zones.append("empty")  # 零命中子题=empty，聚合按非 pure 处理
                continue
            zone = _recompute_zone(
                sub.get("top1_score"),
                pure_min,
                gray_min,
                vector_sim=sub.get("top1_vector_sim"),
                vector_pure_min=vector_pure_min,
            )
            if zone is None:
                return None
            sub_zones.append(zone)
        return _aggregate_round_zone(sub_zones)
    return _recompute_zone(
        row.get("score"),
        pure_min,
        gray_min,
        vector_sim=row.get("top1_vector_sim"),
        vector_pure_min=vector_pure_min,
    )


def _zone_summary(
    zone_rows: list[dict],
    *,
    sub_rows: list[Any] | None = None,
    gate_rows: list[Any] | None = None,
    pure_min: float | None = None,
    gray_min: float | None = None,
    vector_pure_min: float | None = None,
) -> dict:
    """三段置信带分布（REQ-073/A59；gate_payload.zones 反事实落痕）。

    zone_rows 每项 = {zone, zone_before, score, ladder, ladder_ms}（取不到键的留空）；
    sub_rows 与 zone_rows 同序的 `gate_payload.subqueries` 列表（可选——修复轮
    P1-4 全态审批行读取面；存量行无子题分）；
    gate_rows 与 zone_rows 同序的 `gate_payload.gate`（`shadow`/`triggered`；可选）
    ——**按 gate 分列统计反事实弹窗率**（P3 微修复：shadow 反事实行与 enforce 实际
    行不得混算；缺失/非法值归 `unknown` 桶不猜）。
    - zone_counts：阶梯后轮级分区计数（pure/gray/low/no_hit）；
    - zone_before_counts：阶梯前分区计数；
    - ladder：step1（hit/vector_blocked/miss/off）与 step2（upgraded/dropped/stayed/skipped/failed/off）
      计数；ladder_ms：阶梯耗时分位（R57 ≤3s 验证面，gate_ms 不含阶梯）；
      **step1 语义注（REQ-074 修复轮 P2-3）**：vector_blocked=字面命中但向量腿未确认
      （sim 缺失/未达 vector_pure_min），不升格、落 step2 扩档；
    - counterfactual_popup_rate：（gray + low）/ gated（低带阶梯后仍 low 或阶梯关；
      pure 直答轮不计入弹窗分子）——对照 OQ-36 的 40% 上限；**混合口径仅作历史
      对照**，正式判定读 `counterfactual_popup_rate_by_gate`；
    - counterfactual_popup_rate_by_gate：同上按 gate 分列（`shadow`=shadow 反事实行 /
      `triggered`=enforce 实际行 / `unknown`=存量无 gate 键行）；
    - score_dist：轮级 score 分位（未清空子问题 top1_rerank 最大值）；
    - vector_pure_min_consumed（v1.65 双轴）：pure 判定向量门消费值快照——zones 落痕块
      恒带该键（kb_gate 判定时消费值）；双轴前存量行无此键→None 不猜；
    - **pure_rounds_with_nonpure（修复轮 P2-11）**：历史 `zone=pure` 行中含
      low/empty 子题的占比——保守聚合（全部子题 pure 才直答）下这些行即旧
      「一通全通」样本；无子题分的存量行单列 legacy 计数不猜。
    存量行无 zones 键→zone_rows 为空→各面 0 样本（不猜）。--pure-min/--gray-min
    （+--vector-pure-min）覆盖时对 zone_before 做**双轴离线重算**（与 app 侧
    `zone_of` 判定序逐字对齐；阶梯结果不可重算）：优先逐子题
    （`subqueries[].top1_score/top1_vector_sim`）重算后按保守聚合得轮级分区，无子题
    分回退 row 级 score；任一必需证据缺失（pure 线上方向量腿缺样本等）→ 该轮
    **不猜**（`unrecomputable_rounds` 单列，不入 zone_before 分布）。向量门取值：
    显式 `--vector-pure-min` 优先，否则**行内 `zones.vector_pure_min` 快照优先**，
    快照缺失回落 CLI 缺省 0.70（`recomputed_with.vector_pure_min_source` 标注
    `cli_explicit` / `row_snapshot` / `cli_default` / `mixed`）。
    """
    zone_counts: dict[str, int] = {}
    before_counts: dict[str, int] = {}
    step1_counts: dict[str, int] = {}
    step2_counts: dict[str, int] = {}
    scores: list[float] = []
    vector_pure_mins: list[float] = []
    ladder_ms_vals: list[float] = []
    pure_rounds = 0
    pure_checked = 0
    pure_with_nonpure = 0
    pure_legacy_no_subs = 0
    recomputed_rounds = 0
    unrecomputable_rounds = 0
    vector_pure_min_sources: set[str] = set()
    by_gate: dict[str, dict[str, int]] = {}
    subs_seq: list[Any] = (
        sub_rows if sub_rows is not None else [None] * len(zone_rows)
    )
    gate_seq: list[Any] = (
        gate_rows if gate_rows is not None else [None] * len(zone_rows)
    )
    for row, subs, gate in zip(zone_rows, subs_seq, gate_seq):
        if not isinstance(row, dict):
            continue
        zone = row.get("zone")
        if isinstance(zone, str):
            zone_counts[zone] = zone_counts.get(zone, 0) + 1
            # 按 gate 分列（shadow 反事实行 vs enforce 实际行不混算）
            gate_label = gate if isinstance(gate, str) and gate else "unknown"
            bucket = by_gate.setdefault(gate_label, {"gated": 0, "popup": 0})
            bucket["gated"] += 1
            if zone in ("gray", "low"):
                bucket["popup"] += 1
        before = row.get("zone_before")
        if pure_min is not None and gray_min is not None:
            # 向量门取值：显式 CLI 优先，否则行内快照优先、缺失回落 0.70
            row_vpm, row_vpm_src = _resolve_vector_pure_min(row, vector_pure_min)
            recomputed = _recompute_round_zone(
                row, subs, pure_min, gray_min, row_vpm
            )
            # 覆盖请求下分布=重算口径：证据不足（None）不猜，原记录值不混入
            before = recomputed
            if recomputed is not None:
                recomputed_rounds += 1
                vector_pure_min_sources.add(row_vpm_src)
            else:
                # 证据不足（如 pure 线上方向量腿缺样本）→ 不猜、单列计数
                unrecomputable_rounds += 1
        if isinstance(before, str):
            before_counts[before] = before_counts.get(before, 0) + 1
        ladder_raw = row.get("ladder")
        ladder = ladder_raw if isinstance(ladder_raw, dict) else {}
        s1 = ladder.get("step1")
        if isinstance(s1, str):
            step1_counts[s1] = step1_counts.get(s1, 0) + 1
        s2 = ladder.get("step2")
        if isinstance(s2, str):
            step2_counts[s2] = step2_counts.get(s2, 0) + 1
        score = row.get("score")
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            scores.append(float(score))
        vp = row.get("vector_pure_min")  # v1.65 双轴：pure 判定向量门消费值快照
        if isinstance(vp, (int, float)) and not isinstance(vp, bool):
            vector_pure_mins.append(float(vp))
        ladder_ms = row.get("ladder_ms")
        if isinstance(ladder_ms, (int, float)) and not isinstance(ladder_ms, bool):
            ladder_ms_vals.append(float(ladder_ms))
        # 保守聚合审计（P2-11）：pure 轮内是否含非 pure 子题
        if zone == "pure":
            pure_rounds += 1
            if not isinstance(subs, list) or not subs:
                pure_legacy_no_subs += 1
                continue
            pure_checked += 1
            sub_zones: list[Any] = [
                s.get("zone") for s in subs if isinstance(s, dict)
            ]
            if any(z != "pure" for z in sub_zones) or len(sub_zones) != len(subs):
                pure_with_nonpure += 1
    gated = sum(zone_counts.values())
    popup = zone_counts.get("gray", 0) + zone_counts.get("low", 0)
    popup_by_gate = {
        label: {
            "gated": bucket["gated"],
            "popup": bucket["popup"],
            "rate": (bucket["popup"] / bucket["gated"]) if bucket["gated"] else None,
        }
        for label, bucket in by_gate.items()
    }
    return {
        "n_zones": gated,
        "zone_counts": zone_counts,
        "zone_before_counts": before_counts,
        "ladder_step1": step1_counts,
        "ladder_step2": step2_counts,
        "ladder_ms_dist": _dist_summary(ladder_ms_vals),
        "counterfactual_popup_rate": (popup / gated) if gated else None,
        # P3 微修复：按 gate_payload.gate 分列（shadow 反事实行 / triggered 实际行 /
        # unknown 存量无键行）——防两口径混算
        "counterfactual_popup_rate_by_gate": popup_by_gate,
        "pure_rounds": pure_rounds,
        "pure_rounds_checked": pure_checked,
        "pure_rounds_with_nonpure": pure_with_nonpure,
        "pure_rounds_with_nonpure_ratio": (
            (pure_with_nonpure / pure_checked) if pure_checked else None
        ),
        "pure_rounds_legacy_no_subs": pure_legacy_no_subs,
        "score_dist": _dist_summary(scores),
        # v1.65 双轴：向量门消费值快照（双轴前存量行无此键→None 不猜）
        "vector_pure_min_consumed": (
            {"values": sorted(set(vector_pure_mins)), "n_rows": len(vector_pure_mins)}
            if vector_pure_mins
            else None
        ),
        # v1.66 双轴离线重算口径：可重算轮数 / 证据不足不猜的轮数
        "recomputed_rounds": recomputed_rounds,
        "unrecomputable_rounds": unrecomputable_rounds,
        "recomputed_with": (
            {
                "pure_kb_min": pure_min,
                "gray_min": gray_min,
                # None = 未显式指定（逐行快照优先/缺省 0.70）；来源见下一键
                "vector_pure_min": vector_pure_min,
                "vector_pure_min_source": _source_label(
                    vector_pure_min_sources, explicit=vector_pure_min is not None
                ),
            }
            if pure_min is not None and gray_min is not None
            else None
        ),
    }


def _dist_summary(vals: list) -> dict:
    vs = sorted(vals)
    return {
        "n": len(vs),
        "min": vs[0] if vs else None,
        "p5": _percentile(vs, 0.05),
        "p25": _percentile(vs, 0.25),
        "p50": _percentile(vs, 0.50),
        "p75": _percentile(vs, 0.75),
        "p90": _percentile(vs, 0.90),
        "p95": _percentile(vs, 0.95),
        "max": vs[-1] if vs else None,
    }


def _fmt(v):
    return "-" if v is None else f"{v:.4f}"


def _connect(env_path: Path):
    import psycopg2

    env = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env[key.strip()] = value.strip().strip('"').strip("'")
    conn = psycopg2.connect(
        host=env.get("DB_HOST", "127.0.0.1"),
        port=int(env.get("DB_PORT", "15432")),
        user=env.get("DB_USER", ""),
        password=env.get("DB_PASSWORD", ""),
        database=env.get("DB_NAME", ""),
        connect_timeout=5,
    )
    return conn, env


def analyze_db(
    env_path: Path,
    sample_limit: int,
    *,
    zone_pure_min: float | None = None,
    zone_gray_min: float | None = None,
    zone_vector_pure_min: float | None = None,
) -> dict:
    conn, env = _connect(env_path)
    result = {"source": "db", "database": env.get("DB_NAME", "")}
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status, verdict, count(*) FROM turn_approvals WHERE status IN (%s, %s) GROUP BY status, verdict ORDER BY status, verdict",
                ("shadow", "no_hit"),
            )
            by_status_verdict = [
                {"status": r[0], "verdict": r[1], "n": r[2]} for r in cursor.fetchall()
            ]
            total = sum(item["n"] for item in by_status_verdict)
            has_hit = sum(item["n"] for item in by_status_verdict if item["verdict"] == "has_hit")
            result["totals"] = {
                "by_status_verdict": by_status_verdict,
                "gated_rounds": total,
                "popup_rate": (has_hit / total) if total else None,
            }

            cursor.execute(
                "SELECT s.sub->>'top1_score' FROM turn_approvals ta, jsonb_array_elements(ta.hits_summary) AS s(sub) WHERE ta.status IN (%s, %s) AND jsonb_typeof(ta.hits_summary) = 'array' AND jsonb_exists(s.sub, 'top1_score') AND s.sub->>'top1_score' IS NOT NULL",
                ("shadow", "no_hit"),
            )
            result["rerank_top1_dist"] = _dist_summary([float(r[0]) for r in cursor.fetchall()])

            cursor.execute(
                "SELECT s.sub->>'top1_vector_sim' FROM turn_approvals ta, jsonb_array_elements(ta.hits_summary) AS s(sub) WHERE ta.status IN (%s, %s) AND jsonb_typeof(ta.hits_summary) = 'array' AND jsonb_exists(s.sub, 'top1_vector_sim') AND s.sub->>'top1_vector_sim' IS NOT NULL",
                ("shadow", "no_hit"),
            )
            result["vector_top1_dist"] = _dist_summary([float(r[0]) for r in cursor.fetchall()])

            # REQ-073/A59 三段置信带反事实分布（gate_payload.zones——zones.enabled=true
            # 轮次落痕）。**修复轮 P1-4：状态面从 shadow/no_hit/pure_kb 扩到
            # approved/expired/canceled/pending 全态**——enforce 弹窗轮（pending→
            # approved/expired/canceled）恢复载荷亦带 zones 快照，enforce 期反事实
            # 弹窗率分子不再恒 0。存量行无该键→0 样本不猜。
            cursor.execute(
                "SELECT ta.gate_payload->'zones', ta.gate_payload->'subqueries', "
                "ta.gate_payload->>'gate' "
                "FROM turn_approvals ta WHERE ta.status IN (%s, %s, %s, %s, %s, %s, %s) "
                "AND ta.gate_payload ? 'zones'",
                ("pending", "approved", "expired", "canceled", "shadow", "no_hit", "pure_kb"),
            )
            zone_pairs = cursor.fetchall()
            zone_rows = [r[0] for r in zone_pairs]
            sub_rows = [r[1] for r in zone_pairs]
            gate_rows = [r[2] for r in zone_pairs]
            result["zones"] = _zone_summary(
                zone_rows,
                sub_rows=sub_rows,
                gate_rows=gate_rows,
                pure_min=zone_pure_min,
                gray_min=zone_gray_min,
                vector_pure_min=zone_vector_pure_min,
            )

            cursor.execute(
                "SELECT ta.turn_id, t.query, ta.verdict, ta.requested_at, ta.hits_summary FROM turn_approvals ta JOIN turns t ON t.id = ta.turn_id WHERE ta.status = %s ORDER BY ta.requested_at DESC LIMIT %s",
                ("no_hit", sample_limit),
            )
            no_hit_rows = [
                {
                    "turn_id": str(r[0]),
                    "query": r[1],
                    "verdict": r[2],
                    "requested_at": str(r[3]),
                    "hits_summary": r[4],
                }
                for r in cursor.fetchall()
            ]
            result["no_hit_rounds"] = no_hit_rows

            rechecks = []
            for row in no_hit_rows[:sample_limit]:
                query = row["query"] or ""
                keywords = [kw for kw in query.replace("？", " ").split() if len(kw) >= 2][:4]
                cursor.execute("SELECT count(*) FROM kb_chunks")
                count_row = cursor.fetchone()
                chunk_total = int(count_row[0]) if count_row is not None else 0
                cursor.execute("SELECT count(*) FROM kb_chunks WHERE embedding IS NOT NULL")
                count_row = cursor.fetchone()
                embedded = int(count_row[0]) if count_row is not None else 0
                kw_hits = []
                for kw in keywords:
                    cursor.execute(
                        "SELECT count(*) FROM kb_chunks WHERE content ILIKE %s",
                        (f"%{kw}%",),
                    )
                    count_row = cursor.fetchone()
                    kw_hits.append(
                        {
                            "keyword": kw,
                            "chunk_hits": int(count_row[0]) if count_row is not None else 0,
                        }
                    )
                rechecks.append(
                    {
                        "turn_id": row["turn_id"],
                        "query": query,
                        "corpus_chunks": chunk_total,
                        "embedded_chunks": embedded,
                        "keyword_recheck": kw_hits,
                    }
                )
            result["no_hit_recheck"] = rechecks
    finally:
        conn.close()
    return result


def analyze_probe_jsonl(
    path: Path,
    *,
    zone_pure_min: float | None = None,
    zone_gray_min: float | None = None,
    zone_vector_pure_min: float | None = None,
) -> dict:
    records = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    # v1.46 HITL 手动重选：gate=override 行不进分母（判定依据=请求显式携带非 TopK，
    # api.md §7.2 v1.46——override 轮门未跑、行内 verdict 为空/无意义，弹窗率与地板
    # 标定分母只收真实门判定行；db 源结构性天然排除——override 轮无 turn_approvals
    # 行）。存量探针行无 gate 键零剔除（向后兼容批次 0 形态）。
    override_excluded = sum(1 for r in records if r.get("gate") == "override")
    records = [r for r in records if r.get("gate") != "override"]
    total = len(records)
    has_hit = sum(1 for r in records if r.get("verdict") == "has_hit")
    rerank_vals = []
    vector_vals = []
    query_types = {}
    for r in records:
        for sub in r.get("subqueries") or []:
            score = sub.get("top1_rerank_score")
            if isinstance(score, (int, float)):
                rerank_vals.append(float(score))
            vsim = sub.get("top1_vector_sim")
            if isinstance(vsim, (int, float)):
                vector_vals.append(float(vsim))
            qt = sub.get("query_type")
            if qt:
                query_types[qt] = query_types.get(qt, 0) + 1
    no_hit = [
        {"query": r.get("question", ""), "verdict": r.get("verdict", "")}
        for r in records
        if r.get("verdict") == "no_hit"
    ][:8]
    # REQ-073/A59 三段置信带分布（探针行若携带 zones 键——批次 0 存量行无此键→0 样本）
    zone_pairs = [
        (r.get("zones"), r.get("subqueries"), r.get("gate"))
        for r in records
        if isinstance(r.get("zones"), dict)
    ]
    zone_rows = [z for z, _, _ in zone_pairs]
    sub_rows = [s for _, s, _ in zone_pairs]
    gate_rows = [g for _, _, g in zone_pairs]
    return {
        "source": "probe-jsonl",
        "path": str(path),
        "totals": {
            "gated_rounds": total,
            "has_hit_rounds": has_hit,
            "popup_rate": (has_hit / total) if total else None,
            "override_excluded": override_excluded,
            "subquery_query_types": query_types,
        },
        "rerank_top1_dist": _dist_summary(rerank_vals),
        "vector_top1_dist": _dist_summary(vector_vals),
        "zones": _zone_summary(
            zone_rows,
            sub_rows=sub_rows,
            gate_rows=gate_rows,
            pure_min=zone_pure_min,
            gray_min=zone_gray_min,
            vector_pure_min=zone_vector_pure_min,
        ),
        "no_hit_rounds": no_hit,
        "no_hit_recheck": [],
    }


def suggest_floor(dist: dict) -> dict:
    """噪声地板 T 建议值（初判）：地板语义=子问题 top1<T 视同该子问题为空（题级
    任一子问题 ≥T 即弹窗）——T 取分布下缘噪声带与真实带之间 0.05 网格化。样本不足
    时返回 none 不硬凑。正式判定须按题型分组分布复核（OQ-17 mandate）。"""
    if not dist or not dist.get("n"):
        return {"T_suggested": None, "note": "分布样本不足——不硬凑"}
    p25, p50 = dist.get("p25"), dist.get("p50")
    if p25 is None or p50 is None:
        return {"T_suggested": None, "note": "分位数不可得——不硬凑"}
    t = max(0.05, round(min(p25, p50) * 20) / 20)
    return {
        "T_suggested": t,
        "note": (
            f"初判 T≈{t:.2f}（P25 下缘 0.05 网格化；与 kb.route.min_top1_score 量纲不同"
            "不复用 0.012——OQ-17）。样本为初判面，正式判定待运行态分布积累后重跑本脚本"
            "按题型分组复核。"
        ),
    }


def render(result: dict) -> str:
    lines = []
    totals = result.get("totals", {})
    lines.append(f"source={result['source']} gated_rounds={totals.get('gated_rounds')}")
    rate = totals.get("popup_rate")
    lines.append("popup_rate(has_hit 占比)=" + ("-" if rate is None else f"{rate:.3f}"))
    rd = result.get("rerank_top1_dist", {})
    lines.append(
        "rerank_top1: n={n} min={a} p5={b} p25={c} p50={d} p75={e} p90={f} p95={g} max={h}".format(
            n=rd.get("n", 0),
            a=_fmt(rd.get("min")), b=_fmt(rd.get("p5")), c=_fmt(rd.get("p25")),
            d=_fmt(rd.get("p50")), e=_fmt(rd.get("p75")), f=_fmt(rd.get("p90")),
            g=_fmt(rd.get("p95")), h=_fmt(rd.get("max")),
        )
    )
    vd = result.get("vector_top1_dist", {})
    lines.append(
        "vector_top1: n={n} p50={a} p90={b}（不可用=运行态未落行，见批次 5 清点）".format(
            n=vd.get("n", 0), a=_fmt(vd.get("p50")), b=_fmt(vd.get("p90"))
        )
    )
    no_hit = result.get("no_hit_rounds") or []
    lines.append(f"no_hit_rounds_listed={len(no_hit)}")
    for row in no_hit:
        lines.append(f"  - query={row['query'][:60]} verdict={row['verdict']}")
    # REQ-073/A59 三段置信带反事实分布
    zs = result.get("zones") or {}
    zc = zs.get("zone_counts") or {}
    lines.append(
        "zones(反事实): n={n} pure={p} gray={g} low={l} no_hit={nh} 反事实弹窗率={r}".format(
            n=zs.get("n_zones", 0),
            p=zc.get("pure", 0),
            g=zc.get("gray", 0),
            l=zc.get("low", 0),
            nh=zc.get("no_hit", 0),
            r=_fmt(zs.get("counterfactual_popup_rate")),
        )
    )
    # P3 微修复：反事实弹窗率按 gate 分列（shadow 反事实行与 enforce 实际行不混算）
    split = zs.get("counterfactual_popup_rate_by_gate") or {}
    if split:
        parts = [
            "{label}: gated={g} popup={p} rate={r}".format(
                label=label,
                g=bucket.get("gated"),
                p=bucket.get("popup"),
                r=_fmt(bucket.get("rate")),
            )
            for label, bucket in sorted(split.items())
        ]
        lines.append("zones(反事实, 按 gate 分列): " + " | ".join(parts))
    lines.append(
        "zones.ladder: step1={s1} step2={s2}".format(
            s1=zs.get("ladder_step1") or {},
            s2=zs.get("ladder_step2") or {},
        )
    )
    lmd = zs.get("ladder_ms_dist") or {}
    lines.append(
        "zones.ladder_ms(R57 ≤3s 验证面): n={n} p50={a} p95={b} max={c}".format(
            n=lmd.get("n", 0),
            a=_fmt(lmd.get("p50")),
            b=_fmt(lmd.get("p95")),
            c=_fmt(lmd.get("max")),
        )
    )
    lines.append(
        "zones.pure_rounds_with_nonpure(保守聚合审计): pure={p} checked={c} "
        "with_nonpure={w} ratio={r} legacy_no_subs={lg}".format(
            p=zs.get("pure_rounds", 0),
            c=zs.get("pure_rounds_checked", 0),
            w=zs.get("pure_rounds_with_nonpure", 0),
            r=_fmt(zs.get("pure_rounds_with_nonpure_ratio")),
            lg=zs.get("pure_rounds_legacy_no_subs", 0),
        )
    )
    lines.append(
        "zones.zone_before: {b}（recomputed_with={w}；可重算={rc} 不可重算={ur}）".format(
            b=zs.get("zone_before_counts") or {},
            w=zs.get("recomputed_with"),
            rc=zs.get("recomputed_rounds", 0),
            ur=zs.get("unrecomputable_rounds", 0),
        )
    )
    vpm = zs.get("vector_pure_min_consumed")  # v1.65 双轴消费值展示（存量行无键则整行省略）
    if vpm:
        lines.append(
            "zones.vector_pure_min(消费值快照): values={v} n_rows={n}".format(
                v=vpm.get("values"), n=vpm.get("n_rows")
            )
        )
    lines.append(
        "zones.calibration_note: enforce 翻键前 pure_kb_min / vector_pure_min /"
        " gray_min 三键须同批按分位校准（v1.66 双轴）：gray<pure 形态——gray_min"
        " 锚定反事实弹窗率 ≤40%、pure_kb_min 定 rerank 侧 pure 占比、"
        "vector_pure_min 定向量必要门；gray≥pure 形态——gray_min **不参与首轮分区**"
        "（剩余作用面=floor×gray 硬拒收与 step2 维持弹窗区间上界），反事实弹窗率由"
        " vector_pure_min/pure_kb_min 共同决定、灰带=达线向量不足；单校 pure 会使"
        "灰带口径漂移"
    )
    rc = zs.get("recomputed_rounds", 0)
    ur = zs.get("unrecomputable_rounds", 0)
    if rc + ur and ur / (rc + ur) > UNRECOMPUTABLE_WARN_RATIO:
        lines.append(
            "zones.recompute_warning: 不可重算轮占比={r:.1%}（> {t:.0%}）——"
            "重算分布不代表全体达线轮（向量腿缺样本/证据不足，按不猜处理）".format(
                r=ur / (rc + ur), t=UNRECOMPUTABLE_WARN_RATIO
            )
        )
    suggestion = suggest_floor(rd)
    lines.append(f"floor_suggestion: T={suggestion['T_suggested']} note={suggestion['note']}")
    label = "非运行态（批次 0 探针面）" if result["source"] == "probe-jsonl" else "运行态"
    lines.append(
        f"样本量口径：初判样本量 {totals.get('gated_rounds')} 条（{label}）——正式判定待运行态积累"
        "（hitl.enabled 翻键后重跑本脚本即得正式判定输入）"
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="B22 shadow 标定与统计（只读）")
    parser.add_argument("--source", choices=("db", "probe-jsonl"), default="db")
    parser.add_argument("--probe-path", default=".zcode/tmp/hitl_shadow_results.jsonl")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--sample-limit", type=int, default=8)
    parser.add_argument("--json-out", default=None, help="机器可读结果落盘路径（可选）")
    parser.add_argument(
        "--pure-min",
        type=_unit_interval,
        default=None,
        help="REQ-073：离线重算 zone_before 的 pure_kb_min（(0,1]；仅 zone_before 可重算）",
    )
    parser.add_argument(
        "--gray-min",
        type=_unit_interval,
        default=None,
        help="REQ-073：离线重算 zone_before 的 gray_min（(0,1]；仅 zone_before 可重算）",
    )
    parser.add_argument(
        "--vector-pure-min",
        type=_unit_interval,
        default=None,
        help=(
            "REQ-073 v1.66 双轴：离线重算 pure 判定的向量必要门（(0,1]）。"
            "缺省=行内 zones.vector_pure_min 快照优先，快照缺失回落 0.70"
        ),
    )
    args = parser.parse_args()

    if args.source == "db":
        result = analyze_db(
            REPO / args.env,
            args.sample_limit,
            zone_pure_min=args.pure_min,
            zone_gray_min=args.gray_min,
            zone_vector_pure_min=args.vector_pure_min,
        )
    else:
        result = analyze_probe_jsonl(
            REPO / args.probe_path,
            zone_pure_min=args.pure_min,
            zone_gray_min=args.gray_min,
            zone_vector_pure_min=args.vector_pure_min,
        )

    print(render(result))
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(result, ensure_ascii=False, indent=1, default=str),
            encoding="utf-8",
        )
        print(f"json_out={args.json_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
