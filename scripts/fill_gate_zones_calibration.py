"""HITL 门三段置信带标定数据集回填工具（只读库 + 写 CSV；2026-12-09 评审 P2-12）。

用法（仓库根）：
  # 预览取数（不写盘）
  uv run --package search-api python scripts/fill_gate_zones_calibration.py --dry-run
  # 写到副本（不覆盖原 CSV）
  uv run --package search-api python scripts/fill_gate_zones_calibration.py --out /tmp/filled.csv
  # 原地回填
  uv run --package search-api python scripts/fill_gate_zones_calibration.py
  # 人工绑定（复测/取数校验：把某 qid 绑到指定 turn）
  uv run --package search-api python scripts/fill_gate_zones_calibration.py --dry-run \
      --assign Q126=c82c5261-2318-49c2-b380-584c45555875

口径来源：`docs/evals/gate-zones-calibration-spec-20261209.md` v1.1
- §4.1 `zones.zone` → `zone_actual` 映射（pure→pure_kb / gray→gray / low→low / no_hit→low_web）；
- §4.2 基础判定表 + §4.3 特殊判定（无审计行正向证据/NOT_GATED、zones 缺键 N/A、HITL_ASKED、
  step1 硬化、entity_collision、multi_subq 不强判）；
- §1 回填列：actual_output（answer_md 前 200 字压缩空白）/ score（轮级 min 瓶颈子题）/
  zone_actual / verdict / zone_before / ladder_step1 / ladder_step2 / subqueries（逐子题明细）。

取数面（只读）：
- `turns`：按 query 精确匹配最近轮（`--assign` 可覆盖），取 query_type / answer_md；
- `turn_approvals`（UNIQUE(turn_id)）：status / verdict / gate_payload / hits_summary；
  gate_payload 两形态——审计形态（form="audit"）带 zones/subqueries，恢复形态（真弹窗行）
  带 zones?/kb_candidates、逐子题分数取 hits_summary[]（同 kb_gate_subqueries）；
- `turn_events`：`stage_key=rewrite ∧ status=done` 的 `extra.strategy`（direct/verify/web/recall）
  ——§4.4 绕门归因，仅作 dry-run 打印，不写 CSV。

纪律：凭据零打印；`conn.set_session(readonly=True)` 零写库；SQL 全参数绑定；CSV 保持
UTF-8 BOM + CRLF 行尾（评审已核验形态）；零新增依赖（stdlib + 既有 psycopg2-binary）。
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO = Path(__file__).resolve().parents[1]
DEFAULT_CSV = REPO / "docs" / "evals" / "gate-zones-calibration-130.csv"
DEFAULT_ENV = REPO / ".env"

#: §1 回填列（v1.1 = 15 列；缺列即报错，防旧版 11 列文件被静默降级）
REQUIRED_COLUMNS: tuple[str, ...] = (
    "qid",
    "query",
    "query_type",
    "expected_zone",
    "expected_output",
    "source_data",
    "probe",
    "actual_output",
    "score",
    "zone_actual",
    "verdict",
    "zone_before",
    "ladder_step1",
    "ladder_step2",
    "subqueries",
)

#: §4.1 审计实际值 → 数据集词汇
ZONE_MAP: dict[str, str] = {
    "pure": "pure_kb",
    "gray": "gray",
    "low": "low",
    "no_hit": "low_web",
}

#: §4.2 基础判定表（expected_zone × zone_actual；skipped 的 `—` 由 §4.3-1 正向证据单独判定）
_BASE_VERDICT: dict[str, dict[str, str]] = {
    "pure_kb": {
        "pure_kb": "PASS",
        "gray": "MISS",
        "low": "MISS",
        "low_web": "MISS",
    },
    "gray": {
        "pure_kb": "MISS",
        "gray": "PASS",
        "low": "PASS",
        "low_web": "MISS",
    },
    "low_web": {
        "pure_kb": "MISS",
        "gray": "MISS",
        "low": "MISS",
        "low_web": "PASS",
    },
    "skipped": {
        "pure_kb": "MISS",
        "gray": "MISS",
        "low": "MISS",
        "low_web": "MISS",
    },
}

#: 真弹窗状态（§4.3-3）——与门审计行三态 shadow/no_hit/pure_kb 互斥
POPUP_STATUSES: frozenset[str] = frozenset({"pending", "approved", "expired", "canceled"})

DEFAULT_SKIP_TYPES: tuple[str, ...] = ("navigational", "temporal")


# ---------------------------------------------------------------- DB（只读）


def _load_env(env_path: Path) -> dict[str, str]:
    """读取 .env 键值（不打印任何值——凭据零回显）。"""
    env: dict[str, str] = {}
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def _connect(env_path: Path) -> Any:
    import psycopg2  # 既有依赖（pyproject psycopg2-binary）；局部导入避免脚本无库环境失效

    env = _load_env(env_path)
    conn = psycopg2.connect(
        host=env.get("DB_HOST", "127.0.0.1"),
        port=int(env.get("DB_PORT", "15432")),
        user=env.get("DB_USER", ""),
        password=env.get("DB_PASSWORD", ""),
        database=env.get("DB_NAME", ""),
        connect_timeout=8,
    )
    conn.set_session(readonly=True)  # 硬保证：本工具零写库
    return conn


def _fetch_latest_turns(conn: Any, queries: Sequence[str]) -> dict[str, dict[str, Any]]:
    """query → 最近轮（turns.query 精确匹配；同问多轮取 created_at 最新）。"""
    if not queries:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT t.id, t.query, t.query_type, t.status, t.answer_md, t.created_at "
            "FROM turns t WHERE t.query = ANY(%s) ORDER BY t.created_at DESC",
            (list(queries),),
        )
        rows = cur.fetchall()
    latest: dict[str, dict[str, Any]] = {}
    for turn_id, query, query_type, status, answer_md, created_at in rows:
        if query in latest:  # 已取最新（DESC 序）
            continue
        latest[str(query)] = {
            "turn_id": str(turn_id),
            "query_type": query_type,
            "status": status,
            "answer_md": answer_md,
            "created_at": str(created_at),
            "assigned": False,
        }
    return latest


def _fetch_turns_by_id(conn: Any, turn_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    if not turn_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT t.id, t.query, t.query_type, t.status, t.answer_md, t.created_at "
            "FROM turns t WHERE t.id = ANY(%s::uuid[])",
            (list(turn_ids),),
        )
        rows = cur.fetchall()
    out: dict[str, dict[str, Any]] = {}
    for turn_id, query, query_type, status, answer_md, created_at in rows:
        out[str(turn_id)] = {
            "turn_id": str(turn_id),
            "query_type": query_type,
            "status": status,
            "answer_md": answer_md,
            "created_at": str(created_at),
            "assigned": True,
            "query": str(query),
        }
    return out


def _fetch_approvals(conn: Any, turn_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """turn_id → 审批/审计行（UNIQUE(turn_id) 一轮一行）。"""
    if not turn_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT ta.turn_id, ta.status, ta.verdict, ta.gate_payload, ta.hits_summary "
            "FROM turn_approvals ta WHERE ta.turn_id = ANY(%s::uuid[])",
            (list(turn_ids),),
        )
        rows = cur.fetchall()
    out: dict[str, dict[str, Any]] = {}
    for turn_id, status, verdict, gate_payload, hits_summary in rows:
        out[str(turn_id)] = {
            "status": status,
            "verdict": verdict,
            "gate_payload": gate_payload if isinstance(gate_payload, Mapping) else None,
            "hits_summary": hits_summary if isinstance(hits_summary, list) else [],
        }
    return out


def _fetch_rewrite_strategies(conn: Any, turn_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """turn_id → 首帧 stage(rewrite,done) 的 extra.strategy/decision_source（§4.4 归因）。"""
    if not turn_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT te.turn_id, te.payload->'extra'->>'strategy', "
            "te.payload->'extra'->>'decision_source' "
            "FROM turn_events te WHERE te.turn_id = ANY(%s::uuid[]) "
            "AND te.event_type = 'stage' "
            "AND te.payload->>'stage_key' = 'rewrite' "
            "AND te.payload->>'status' = 'done' "
            "ORDER BY te.turn_id, te.seq",
            (list(turn_ids),),
        )
        rows = cur.fetchall()
    out: dict[str, dict[str, Any]] = {}
    for turn_id, strategy, decision_source in rows:
        key = str(turn_id)
        if key in out:  # 首帧为准（后续同 key 帧为 manual_reselect/判定叠加）
            continue
        out[key] = {"strategy": strategy, "decision_source": decision_source}
    return out


# ---------------------------------------------------------------- 取数与判定


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _subquery_entries(approval: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """逐子题条目：优先审计 payload.subqueries，回落 hits_summary（弹窗行）。"""
    if approval is None:
        return []
    payload = approval.get("gate_payload")
    if isinstance(payload, Mapping):
        subs = payload.get("subqueries")
        if isinstance(subs, list) and subs:
            return [dict(item) for item in subs if isinstance(item, Mapping)]
    hits = approval.get("hits_summary")
    if isinstance(hits, list):
        return [dict(item) for item in hits if isinstance(item, Mapping)]
    return []


def _zones_block(approval: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    if approval is None:
        return None
    payload = approval.get("gate_payload")
    if not isinstance(payload, Mapping):
        return None
    zones = payload.get("zones")
    return zones if isinstance(zones, Mapping) else None


def _map_zone(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw:
        return None
    return ZONE_MAP.get(raw, raw)


def _format_score(value: float | None) -> str:
    return "" if value is None else f"{value:.4f}"


def _format_subqueries(entries: Sequence[Mapping[str, Any]]) -> str:
    parts: list[str] = []
    for index, item in enumerate(entries):
        zone = item.get("zone")
        src = item.get("zone_src")
        score = _as_float(item.get("top1_score"))
        parts.append(
            "#{i}={src}/{zone}/{score}".format(
                i=item.get("query_index", index) if isinstance(item.get("query_index"), int) else index,
                src=src if isinstance(src, str) and src else "-",
                zone=zone if isinstance(zone, str) and zone else "-",
                score=_format_score(score) or "-",
            )
        )
    return "|".join(parts)


def _answer_head(answer_md: Any, limit: int = 200) -> str:
    if not isinstance(answer_md, str):
        return ""
    flat = " ".join(answer_md.split())
    return flat[:limit]


def _decide_verdict(
    *,
    expected_zone: str,
    probe: str,
    row_query_type: str | None,
    approval: Mapping[str, Any] | None,
    mapped_zone: str | None,
    zone_before: str | None,
    step1: str | None,
    skip_types: Sequence[str],
) -> str:
    """§4 判定（顺序即优先级：无审计行 → 弹窗 → 分区缺失 → probe/基础表）。"""
    if approval is None:
        # §4.3-1：跳门正向证据=判型命中 skip_query_types 且无审计行
        if row_query_type is not None and row_query_type in skip_types:
            return "PASS"
        return "NOT_GATED"
    if str(approval.get("status")) in POPUP_STATUSES:
        return "HITL_ASKED"  # §4.3-3（分区仍照录）
    if mapped_zone is None:
        return "N/A"  # §4.3-2：zones 键缺失=分区未产生
    if expected_zone == "skipped":
        return "MISS"  # 期望跳门却进门=跳门失效（归因见 spec §4.4）
    if probe == "multi_subq":
        return "PASS" if mapped_zone == "pure_kb" else "N/A"  # §4.3-6 不强判
    if probe == "step1_short_ascii":
        if mapped_zone == "pure_kb":
            return "MISS"  # 升格 pure=过置信（含 step2 扩档升格）
        if step1 == "hit":
            return "MISS"  # 硬化未生效（step1 直接升格）
        if zone_before == "gray" and step1 == "miss" and mapped_zone in ("gray", "low"):
            return "PASS"  # §4.3-4 硬化验证通过
        if mapped_zone == "low_web":
            return "PASS"  # §3 容差：允许 web 直达
        return "MISS"
    if probe == "entity_collision":
        return "PASS" if mapped_zone in ("pure_kb", "gray") else "MISS"  # §4.3-5
    table = _BASE_VERDICT.get(expected_zone)
    if table is None:
        return "N/A"
    return table.get(mapped_zone, "N/A")


def _fill_row(
    row: dict[str, str],
    *,
    turn: Mapping[str, Any] | None,
    approval: Mapping[str, Any] | None,
    strategy: Mapping[str, Any] | None,
    skip_types: Sequence[str],
) -> None:
    """就地写回填列（§1 八列）。"""
    expected_zone = row.get("expected_zone", "")
    probe = row.get("probe", "")
    row_query_type = str(turn.get("query_type")) if turn is not None else None

    zones = _zones_block(approval)
    zone_raw = zones.get("zone") if isinstance(zones, Mapping) else None
    zone_before_raw = zones.get("zone_before") if isinstance(zones, Mapping) else None
    ladder = zones.get("ladder") if isinstance(zones, Mapping) else None
    step1 = ladder.get("step1") if isinstance(ladder, Mapping) else None
    step2 = ladder.get("step2") if isinstance(ladder, Mapping) else None

    mapped_zone = _map_zone(zone_raw)
    mapped_before = _map_zone(zone_before_raw)

    entries = _subquery_entries(approval)
    scores = [s for s in (_as_float(item.get("top1_score")) for item in entries) if s is not None]
    round_min = min(scores) if scores else None

    row["actual_output"] = _answer_head(turn.get("answer_md")) if turn is not None else ""
    row["score"] = _format_score(round_min)
    row["zone_actual"] = mapped_zone if mapped_zone is not None else "—"
    row["zone_before"] = mapped_before if mapped_before is not None else "—"
    row["ladder_step1"] = str(step1) if isinstance(step1, str) and step1 else ""
    row["ladder_step2"] = str(step2) if isinstance(step2, str) and step2 else ""
    row["subqueries"] = _format_subqueries(entries)
    row["verdict"] = _decide_verdict(
        expected_zone=expected_zone,
        probe=probe,
        row_query_type=row_query_type,
        approval=approval,
        mapped_zone=mapped_zone,
        zone_before=mapped_before,
        step1=step1 if isinstance(step1, str) else None,
        skip_types=skip_types,
    )
    # 归因打印（不写 CSV）：probe=bypass_risk / NOT_GATED 行提示 strategy
    if row["verdict"] in ("NOT_GATED", "N/A") and strategy is not None:
        row.setdefault("_note", "")
        row["_note"] = (
            f"strategy={strategy.get('strategy')} "
            f"decision_source={strategy.get('decision_source')} "
            f"query_type={row_query_type}"
        )


# ---------------------------------------------------------------- main


def _parse_assign(values: Sequence[str]) -> dict[str, str]:
    assign: dict[str, str] = {}
    for item in values:
        qid, sep, turn_id = item.partition("=")
        if not sep or not qid.strip() or not turn_id.strip():
            raise SystemExit(f"--assign 形态应为 QID=turn_id（收到 {item!r}）")
        assign[qid.strip()] = turn_id.strip()
    return assign


def _read_csv(csv_path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = list(reader.fieldnames or [])
        rows = [dict(row) for row in reader]
    missing = [c for c in REQUIRED_COLUMNS if c not in fieldnames]
    if missing:
        raise SystemExit(
            "CSV 缺少 v1.1 回填列 " + ", ".join(missing)
            + "（期望 15 列；旧版 11 列文件请先按 spec v1.1 §1 升级）"
        )
    return fieldnames, rows


def _write_csv(csv_path: Path, fieldnames: Sequence[str], rows: Sequence[Mapping[str, str]]) -> None:
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(fieldnames), lineterminator="\r\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in fieldnames})


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HITL 门三段置信带标定数据集回填（只读库）")
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV, help="数据集 CSV 路径（默认仓库内 130 题集）")
    parser.add_argument("--env", type=Path, default=DEFAULT_ENV, help=".env 路径（默认仓库根）")
    parser.add_argument("--dry-run", action="store_true", help="只打印取数与计数，不写盘")
    parser.add_argument("--out", type=Path, default=None, help="输出到副本路径（不覆盖 --csv）")
    parser.add_argument(
        "--assign",
        action="append",
        default=[],
        metavar="QID=TURN_ID",
        help="人工绑定（复测/校验用；可重复）",
    )
    parser.add_argument(
        "--skip-types",
        default=",".join(DEFAULT_SKIP_TYPES),
        help="跳门题型集合（须与运行态 hitl.skip_query_types 一致；缺省 navigational,temporal）",
    )
    args = parser.parse_args(argv)

    csv_path: Path = args.csv
    fieldnames, rows = _read_csv(csv_path)
    skip_types = tuple(item.strip() for item in str(args.skip_types).split(",") if item.strip())
    assign = _parse_assign(args.assign)

    unknown = [qid for qid in assign if qid not in {r["qid"] for r in rows}]
    if unknown:
        raise SystemExit(f"--assign 含未知 qid：{unknown}")

    conn = _connect(args.env)
    try:
        queries = [r["query"] for r in rows if r["qid"] not in assign]
        latest = _fetch_latest_turns(conn, queries)
        by_turn_id = _fetch_turns_by_id(conn, list(assign.values()))
        # qid → turn
        matched: dict[str, dict[str, Any]] = {}
        for row in rows:
            qid = row["qid"]
            if qid in assign:
                turn = by_turn_id.get(assign[qid])
                if turn is None:
                    print(f"[warn] {qid} 绑定的 turn 不存在：{assign[qid]}", file=sys.stderr)
                    continue
                matched[qid] = turn
            else:
                turn = latest.get(row["query"])
                if turn is not None:
                    matched[qid] = turn

        turn_ids = [turn["turn_id"] for turn in matched.values()]
        approvals = _fetch_approvals(conn, turn_ids)
        strategies = _fetch_rewrite_strategies(conn, turn_ids)

        for row in rows:
            turn = matched.get(row["qid"])
            approval = approvals.get(turn["turn_id"]) if turn is not None else None
            strategy = strategies.get(turn["turn_id"]) if turn is not None else None
            _fill_row(
                row,
                turn=turn,
                approval=approval,
                strategy=strategy,
                skip_types=skip_types,
            )
    finally:
        conn.close()

    # ---- 摘要（按 expected_zone 分列 verdict；NOT_GATED/未匹配逐条打印） ----
    verdict_counts: Counter[tuple[str, str]] = Counter()
    zone_counts: Counter[str] = Counter()
    notes: list[str] = []
    for row in rows:
        verdict_counts[(row["expected_zone"], row["verdict"] or "(空)")] += 1
        zone_counts[row["zone_actual"] or "(空)"] += 1
        if row["verdict"] in ("NOT_GATED", "N/A") or not row["actual_output"]:
            notes.append(
                f"  {row['qid']:<5} expected={row['expected_zone']:<8} actual={row['zone_actual']:<8} "
                f"verdict={row['verdict'] or '(空)':<10} probe={row['probe'] or '-':<18} "
                f"{row.get('_note', '')}"
            )

    print(f"CSV: {csv_path}")
    print(f"行数: {len(rows)}  匹配到轮次: {len(matched)}  未匹配: {len(rows) - len(matched)}")
    print("verdict 分布（expected_zone × verdict）：")
    for (expected, verdict), count in sorted(verdict_counts.items()):
        print(f"  {expected:<9} {verdict:<11} {count}")
    print("zone_actual 分布：" + ", ".join(f"{k}={v}" for k, v in sorted(zone_counts.items())))
    if notes:
        print("非 PASS/MISS 或未取到答案的行：")
        print("\n".join(notes))

    if args.dry_run:
        print("[dry-run] 未写盘")
        return 0

    out_path = args.out if args.out is not None else csv_path
    _write_csv(out_path, fieldnames, rows)
    print(f"已写入: {out_path}（UTF-8 BOM + CRLF）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
