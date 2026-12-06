"""REQ-071 D 段：语料外专名回归探针（检索层确定性面；**只读**）。

打的是什么链：批 1 生产代码逐字复用，零 fork——

    extract_proper_terms（kb_literal_vet，四规则 + 停用词并集）
      → kb_gate._run_literal_vet（hitl.literal_vet 键族读取 + 一轮合并查询 +
        失败/超时/形状不符回落 unknown）
      → KbRetriever.literal_exists_batch（pg ILIKE 子串原语，ready 门 +
        user_id 恒携带 + 通配符转义 + 1s 超时）

零 LLM / 零 SSE / 零写库 / 零 Nacos 写：只发 SELECT；**「零写库」经运行时守卫强制**
（`attach_read_only_guard` 在 SQLAlchemy `before_cursor_execute` 上做语句头白名单，
非 SELECT/WITH/SET/SHOW/EXPLAIN 立即抛错——探针进程内挂载，生产代码零改动）。
embedding 与 ES 不触碰（→ 不跑检索腿，见「判定口径」）。

判定口径（确定性代理，如实标注边界）：
- 单子问题形态。`literal_vet.state == "absent"` ⇒ 该子问题 `top_k_count` 被清 0
  ⇒ `verdict=no_hit`（absent 清空与 noise_floor 为 OR，检索面**不可翻案**）——
  所以 OOV 组的 no_hit 率 = absent 占比，是**下界保证**而非检索实测；
- `present` / `unknown` ⇒ 判定未定（本探针不跑 embedding/ES，不臆测 no_hit）；
- 改写面（rewrite 是否保留专名，plan §5 R-c）零 LLM 不可跑——观测位挂账，
  本探针按题面原文当单子问题，方向保守（改写丢名 ⇒ 生产漏放而非误压）。

分组与目标（plan §3.4 / PRD REQ-071 第四段）：
- `oov`（语料外构造性假专名）：no_hit 率目标 **100%**（任何非 absent 即红）；
- `control`（语料内对照组）：误压率（false absent）目标 **≤2%**；
  - `control_core`=覆盖形真名（停用词/链规则误压面）；
  - `ai_geo_variant`=批 1 已知盲区（空格分隔形）量化桶，**单列**不进 2% 分母；
    同时给出「混入全组」的合并误压率供裁决（大小敏感性不掩盖）。

用法（仓库根执行）::

    uv run --package search-api python scripts/eval/run_kb_oov_probe.py --help
    uv run --package search-api python scripts/eval/run_kb_oov_probe.py \
        --env .env --jsonl-out docs/evals/kb_oov-probe-dev-20261205.jsonl
    uv run --package search-api python scripts/eval/run_kb_oov_probe.py \
        --env .env.test --user-id <uuid> --jsonl-out <path>

退出码：0=跑完且目标全达标；2=跑完但存在目标缺口（红牌，明细见输出）；
1=运行面失败（探针文件缺失/DB 不可达/链路异常）。

凭据纪律：DB_ 组从 --env 指定文件读入进程环境（覆盖外层残留值，同 integration
conftest 口径），**值不打印**；SQL 全部经生产代码绑定参数；输出只含库名与计数。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]  # scripts/eval/<this> → 仓库根
DEFAULT_PROBE = REPO / "scripts" / "eval" / "probes" / "kb_oov.json"
SPEC_DATA_ID = "ai_search.agent.spec.json"

#: 目标线（plan §3.4；本文件唯一出处，报告与断言同源）
OOV_NO_HIT_TARGET = 1.0
CONTROL_FALSE_SUPPRESSION_TARGET = 0.02

#: 明细/汇总里的 outcome_class 取值（单子问题 × 期望）
CLASS_CORRECT_SUPPRESSED = "correct_suppressed"  # expect absent → absent
CLASS_FALSE_PRESENT = "false_present"  # expect absent → present（假阳性）
CLASS_FAIL_OPEN = "fail_open"  # expect absent → unknown（漏放：不判空）
CLASS_CORRECT_PRESENT = "correct_present"  # expect present → present
CLASS_FALSE_ABSENT = "false_absent"  # expect present → absent（★误压）
CLASS_DETECTION_GAP = "detection_gap"  # expect present → unknown（未覆盖，不误压）
CLASS_EXPECTED_FAIL_OPEN = "expected_fail_open"  # expect unknown → unknown（盲区既定形态）
CLASS_UNEXPECTED_ABSENT = "unexpected_absent"  # expect unknown → absent
CLASS_UNEXPECTED_PRESENT = "unexpected_present"  # expect unknown → present


# ---------------------------------------------------------------------------
# 纯函数面（unit 经 importlib 装载；零 DB 零网络）
# ---------------------------------------------------------------------------
def rate(numerator: int, denominator: int) -> float:
    """比例（分母 0 → 0.0；四位小数——与 analyze_hitl_shadow 同口径）。"""
    return round(numerator / denominator, 4) if denominator else 0.0


def classify_outcome(expect: str, state: str | None) -> str:
    """(期望, 观测 state) → outcome_class（未知 state 按 unknown 处理，不擅自当命中）。"""
    observed = state if state in ("present", "absent", "unknown") else "unknown"
    if expect == "absent":
        return {
            "absent": CLASS_CORRECT_SUPPRESSED,
            "present": CLASS_FALSE_PRESENT,
            "unknown": CLASS_FAIL_OPEN,
        }[observed]
    if expect == "present":
        return {
            "present": CLASS_CORRECT_PRESENT,
            "absent": CLASS_FALSE_ABSENT,
            "unknown": CLASS_DETECTION_GAP,
        }[observed]
    # expect == "unknown"（盲区既定形态：正确系统也只能 fail-open）
    return {
        "unknown": CLASS_EXPECTED_FAIL_OPEN,
        "absent": CLASS_UNEXPECTED_ABSENT,
        "present": CLASS_UNEXPECTED_PRESENT,
    }[observed]


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """分组汇总 + 目标判定（纯函数；rows=逐题明细）。"""
    def _bucket(name: str) -> list[dict[str, Any]]:
        return [r for r in rows if r.get("bucket") == name]

    oov = _bucket("oov")
    core = _bucket("control_core")
    variant = _bucket("ai_geo_variant")
    stopword = _bucket("stopword")
    all_control = core + variant

    def _count(items: list[dict[str, Any]], cls: str) -> int:
        return sum(1 for r in items if r.get("outcome_class") == cls)

    oov_suppressed = _count(oov, CLASS_CORRECT_SUPPRESSED)
    oov_summary = {
        "n": len(oov),
        "suppressed_absent": oov_suppressed,
        "false_present": _count(oov, CLASS_FALSE_PRESENT),
        "fail_open_unknown": _count(oov, CLASS_FAIL_OPEN),
        "no_hit_rate": rate(oov_suppressed, len(oov)),
        "target": OOV_NO_HIT_TARGET,
        "pass": bool(oov) and oov_suppressed == len(oov),
    }

    def _control_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
        false_absent = _count(items, CLASS_FALSE_ABSENT)
        return {
            "n": len(items),
            "false_absent": false_absent,
            "detection_gap_unknown": _count(items, CLASS_DETECTION_GAP),
            "false_suppression_rate": rate(false_absent, len(items)),
            "target": CONTROL_FALSE_SUPPRESSION_TARGET,
            "pass": bool(items)
            and rate(false_absent, len(items)) <= CONTROL_FALSE_SUPPRESSION_TARGET,
            "false_absent_ids": [
                r["id"] for r in items if r.get("outcome_class") == CLASS_FALSE_ABSENT
            ],
        }

    core_summary = _control_summary(core)
    all_summary = _control_summary(all_control)
    variant_summary = {
        "n": len(variant),
        "false_absent": _count(variant, CLASS_FALSE_ABSENT),
        "expected_fail_open": _count(variant, CLASS_EXPECTED_FAIL_OPEN),
        "unexpected_present": _count(variant, CLASS_UNEXPECTED_PRESENT),
        "false_absent_ids": [
            r["id"] for r in variant if r.get("outcome_class") == CLASS_FALSE_ABSENT
        ],
        "fail_open_ids": [
            r["id"] for r in variant if r.get("outcome_class") == CLASS_EXPECTED_FAIL_OPEN
        ],
    }
    stopword_summary = {
        "n": len(stopword),
        "suppressed_at_extraction": _count(stopword, CLASS_EXPECTED_FAIL_OPEN),
        "leaked_terms": len(stopword) - _count(stopword, CLASS_EXPECTED_FAIL_OPEN),
        "leaked_ids": [
            r["id"]
            for r in stopword
            if r.get("outcome_class") != CLASS_EXPECTED_FAIL_OPEN
        ],
        "note": "R-a 缓解第一道（代码停用词表）实证面——信息桶，不进 100%/2% 门禁",
    }
    gates = {
        "oov_no_hit_100pct": "PASS" if oov_summary["pass"] else "FAIL",
        "control_core_false_suppression_le2pct": "PASS"
        if core_summary["pass"]
        else "FAIL",
        "control_all_false_suppression_le2pct": "PASS"
        if all_summary["pass"]
        else "FAIL",
        "blind_spot_quantified": "OPEN"
        if variant_summary["false_absent"]
        else "CLEAN",
        # 信息面：不达标只记 INFO_MISS（不参与退出码判定）
        "stopword_mitigation": "PASS"
        if stopword and stopword_summary["leaked_terms"] == 0
        else "INFO_MISS",
    }
    return {
        "oov": oov_summary,
        "control_core": core_summary,
        "control_all": all_summary,
        "ai_geo_variant": variant_summary,
        "stopword": stopword_summary,
        "gates": gates,
    }


def render(summary: dict[str, Any], meta: dict[str, Any]) -> str:
    """人读面（判定表 + 逐桶数字；明细走 JSONL）。"""
    lines: list[str] = []
    lines.append(
        "== REQ-071 D 段语料外专名探针 == db={db} user={user} corpus(ready_docs={docs},"
        " chunks={chunks})".format(
            db=meta.get("database", "?"),
            user=meta.get("user_id", "?"),
            docs=meta.get("ready_docs", "?"),
            chunks=meta.get("chunks", "?"),
        )
    )
    oov = summary["oov"]
    lines.append(
        "oov（语料外）: n={n} absent={s} false_present={fp} fail_open={fo}"
        " → no_hit 率={r:.2%} 目标={t:.0%} [{g}]".format(
            n=oov["n"], s=oov["suppressed_absent"], fp=oov["false_present"],
            fo=oov["fail_open_unknown"], r=oov["no_hit_rate"], t=oov["target"],
            g=summary["gates"]["oov_no_hit_100pct"],
        )
    )
    core = summary["control_core"]
    lines.append(
        "control_core（覆盖形真名）: n={n} 误压={fa} detection_gap={dg}"
        " → 误压率={r:.2%} 目标≤{t:.0%} [{g}]".format(
            n=core["n"], fa=core["false_absent"], dg=core["detection_gap_unknown"],
            r=core["false_suppression_rate"], t=core["target"],
            g=summary["gates"]["control_core_false_suppression_le2pct"],
        )
    )
    v = summary["ai_geo_variant"]
    lines.append(
        "ai_geo_variant（空格形盲区桶）: n={n} 误压={fa}{ids} 既定 fail_open={fo}"
        " 意外 present={up}".format(
            n=v["n"], fa=v["false_absent"], ids=v["false_absent_ids"],
            fo=v["expected_fail_open"], up=v["unexpected_present"],
        )
    )
    allc = summary["control_all"]
    lines.append(
        "control_all（core+变体混入）: n={n} 误压={fa} → 误压率={r:.2%} [{g}]".format(
            n=allc["n"], fa=allc["false_absent"], r=allc["false_suppression_rate"],
            g=summary["gates"]["control_all_false_suppression_le2pct"],
        )
    )
    sw = summary["stopword"]
    lines.append(
        "stopword（R-a 停用词缓解，信息面）: n={n} 提取期已抑制={s} 泄漏={lk}{ids}".format(
            n=sw["n"], s=sw["suppressed_at_extraction"], lk=sw["leaked_terms"],
            ids=sw["leaked_ids"] or "",
        )
    )
    lines.append("门禁：" + " | ".join(f"{k}={v}" for k, v in summary["gates"].items()))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 运行面（env 注入 + 生产链调用；导入全部延迟到 env 注入之后）
# ---------------------------------------------------------------------------
def load_env_file(path: Path) -> dict[str, str]:
    """解析 .env 风格文件（KEY=VALUE；忽略注释/空行；去引号）。"""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def inject_db_env(values: dict[str, str], *, db_name: str = "") -> None:
    """只注入 DB_ 前缀（覆盖外层残留，防探针打错库；同 integration conftest 纪律）。

    `db_name` 非空时覆盖 DB_NAME（隔离探针库场景：同一 .env.test 指向自建 `*_test_db`）。
    """
    for key, value in values.items():
        if key.startswith("DB_") and value:
            os.environ[key] = value
    if db_name:
        os.environ["DB_NAME"] = db_name
    os.environ.setdefault("LOG_FILE_DIR", "tmp/logs")
    # 探针进程日志面收敛：SQL 慢查询/调试日志不进人读输出（不改任何业务行为）
    os.environ["LOG_LEVEL"] = "ERROR"


def _runtime_stoplist() -> tuple[str, ...]:
    """运行态 `hitl.literal_vet.stoplist`（磁盘快照 → 缺省空；只读，不读 Nacos）。"""
    from app.config_center.cache import read_disk_snapshot
    from app.core.config import nacos_settings

    try:
        spec = read_disk_snapshot(Path(nacos_settings.snapshot_dir), SPEC_DATA_ID)
    except Exception:  # noqa: BLE001 —— 快照损坏按缺失回落（L3 同语义）
        spec = None
    hitl = spec.get("hitl") if isinstance(spec, dict) else None
    section = hitl.get("literal_vet") if isinstance(hitl, dict) else None
    raw = section.get("stoplist") if isinstance(section, dict) else None
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(str(item) for item in raw if isinstance(item, str))


async def _corpus_stats(user_id: str) -> dict[str, int]:
    from sqlalchemy import text as sql_text

    from app.db.session import get_session_factory

    async with get_session_factory()() as session:
        ready = await session.scalar(
            sql_text(
                "SELECT count(*) FROM kb_documents"
                " WHERE user_id = :uid AND status = :st"
            ),
            {"uid": user_id, "st": "ready"},
        )
        chunks = await session.scalar(
            sql_text("SELECT count(*) FROM kb_chunks WHERE user_id = :uid"),
            {"uid": user_id},
        )
    return {"ready_docs": int(ready or 0), "chunks": int(chunks or 0)}


async def _resolve_user_id(explicit: str) -> str:
    """缺省 = ready 语料最多的用户（与检索同域；SA-4 语义）。"""
    if explicit:
        return explicit
    from sqlalchemy import text as sql_text

    from app.db.session import get_session_factory

    async with get_session_factory()() as session:
        row = (
            await session.execute(
                sql_text(
                    "SELECT user_id FROM kb_documents WHERE status = :st"
                    " GROUP BY user_id ORDER BY count(*) DESC LIMIT 1"
                ),
                {"st": "ready"},
            )
        ).first()
    if row is None:
        raise SystemExit("探针失败：库内无 ready 语料用户——先确认 --env 指向的库有语料")
    return str(row.user_id)


async def run_probe(probe: dict[str, Any], *, user_id: str, stoplist: tuple[str, ...]) -> list[dict[str, Any]]:
    """逐题跑生产链（enabled=true 强制——探针测的是腿本身），返回明细行。"""
    from app.agent.nodes.kb_gate import _run_literal_vet
    from app.agent.nodes.kb_literal_vet import extract_proper_terms
    from app.rag.retrieval import get_kb_retriever

    retriever = get_kb_retriever()
    section = {"enabled": True, "stoplist": list(stoplist)}
    rows: list[dict[str, Any]] = []
    for group in ("oov", "control", "stopword"):
        for item in probe["groups"].get(group, []):
            query = str(item["query"])
            try:
                outcome = (
                    await _run_literal_vet(
                        section, [query], retriever=retriever, user_id=user_id
                    )
                )[0]
                state = getattr(outcome, "state", None)
                term_count = getattr(outcome, "term_count", None)
                error = None
            except Exception as exc:  # noqa: BLE001 —— 探针面如实记失败，不吞成 absent
                state, term_count = "unknown", 0
                error = f"{type(exc).__name__}: {exc}"
            rows.append(
                {
                    "id": item["id"],
                    "bucket": item["bucket"],
                    "term": item["term"],
                    "shape": item.get("shape"),
                    "query": query,
                    "expect": item["expect"],
                    "known_gap": item.get("known_gap"),
                    "state": state,
                    "term_count": term_count,
                    "extracted_terms": list(extract_proper_terms(query, stoplist=stoplist)),
                    "outcome_class": classify_outcome(item["expect"], state),
                    "corpus_hits": item.get("corpus_hits"),
                    "error": error,
                }
            )
    return rows


async def _probe_session(
    probe: dict[str, Any], *, explicit_user: str, stoplist: tuple[str, ...]
) -> tuple[str, dict[str, int], list[dict[str, Any]]]:
    """单事件循环内完成解析用户/语料计数/逐题探测，收尾释放引擎（同引擎同 loop）。"""
    user_id = await _resolve_user_id(explicit_user)
    stats = await _corpus_stats(user_id)
    rows = await run_probe(probe, user_id=user_id, stoplist=stoplist)
    return user_id, stats, rows


#: 只读守卫放行的语句头（探针链只应有 SELECT；SET/SHOW 留给驱动的会话参数面）
_READ_ONLY_STATEMENT_HEADS = frozenset({"SELECT", "WITH", "SET", "SHOW", "EXPLAIN"})


def statement_head(statement: str) -> str:
    """SQL 语句头（大写；空语句 → 空串）——只读守卫的判定面（纯函数，单测可锁）。"""
    stripped = statement.strip()
    return stripped.split(None, 1)[0].upper() if stripped else ""


def attach_read_only_guard() -> None:
    """把「非只读语句即抛」守卫挂到生产引擎（探针进程内，不改生产代码）。

    引擎由生产 `get_engine()` 建、会话由生产 `KbRetriever` 建——本守卫在 SQLAlchemy
    `before_cursor_execute` 上做语句头白名单，任何 INSERT/UPDATE/DELETE/DROP 立即
    抛错。这样「零写库」由**运行时强制**而不是只靠代码目检。
    """
    from sqlalchemy import event

    from app.db.session import get_engine

    engine = get_engine().sync_engine

    def _guard(conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool) -> None:
        head = statement_head(statement)
        if head not in _READ_ONLY_STATEMENT_HEADS:
            raise RuntimeError(f"只读守卫拦截：探针进程出现非只读语句 {head!r}")

    event.listen(engine, "before_cursor_execute", _guard, insert=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="REQ-071 D 段语料外专名回归探针（只读；生产链零 LLM 零 SSE）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  uv run --package search-api python scripts/eval/run_kb_oov_probe.py --env .env\n"
            "  uv run --package search-api python scripts/eval/run_kb_oov_probe.py \\\n"
            "      --env .env.test --user-id 00000000-0000-4000-8000-000000000001 \\\n"
            "      --jsonl-out docs/evals/kb_oov-probe-test-db-20261205.jsonl\n"
            "退出码：0=目标全达标；2=有目标缺口（红牌）；1=运行面失败"
        ),
    )
    parser.add_argument("--probe", default=str(DEFAULT_PROBE), help="探针 fixture 路径（默认 scripts/eval/probes/kb_oov.json）")
    parser.add_argument("--env", default=".env", help="DB_ 组来源文件（默认 .env；test 库用 .env.test）")
    parser.add_argument("--user-id", default="", help="语料属主 user_id（缺省=ready 语料最多的用户）")
    parser.add_argument(
        "--db-name", default="", help="覆盖 DB_NAME（隔离探针库：与 --env 同一实例、不同库名）"
    )
    parser.add_argument("--jsonl-out", default=None, help="逐题明细 JSONL 落盘路径（可选）")
    parser.add_argument("--summary-out", default=None, help="汇总 JSON 落盘路径（可选）")
    parser.add_argument(
        "--verbose", action="store_true", help="保留 loguru 日志输出（缺省静音，只留探针自身报告）"
    )
    args = parser.parse_args(argv)

    probe_path = Path(args.probe) if Path(args.probe).is_absolute() else REPO / args.probe
    env_path = Path(args.env) if Path(args.env).is_absolute() else REPO / args.env
    if not probe_path.is_file():
        print(f"探针 fixture 缺失：{probe_path}", file=sys.stderr)
        return 1
    if not env_path.is_file():
        print(f"env 文件缺失：{env_path}", file=sys.stderr)
        return 1

    probe = json.loads(probe_path.read_text(encoding="utf-8"))
    if not isinstance(probe.get("groups"), dict):
        print("探针 fixture 形态不符：缺 groups", file=sys.stderr)
        return 1

    inject_db_env(load_env_file(env_path), db_name=args.db_name)

    if not args.verbose:
        # 探针进程日志面：缺省静音 loguru 全部 sink（DB 调试/慢查询记录不进人读输出）；
        # 逐题错误已在明细行 error 字段留痕，不靠日志
        try:
            from loguru import logger

            logger.remove()
        except Exception:  # noqa: BLE001 —— 日志面收敛失败不影响探测
            pass

    from app.core.config import db_settings  # 注入之后导入，settings 取到目标库

    database = db_settings.name
    stoplist = _runtime_stoplist()

    async def _run_all() -> tuple[str, dict[str, int], list[dict[str, Any]]]:
        try:
            attach_read_only_guard()  # 只读运行时强制（引擎建好后挂，覆盖全部会话）
            return await _probe_session(
                probe, explicit_user=args.user_id, stoplist=stoplist
            )
        finally:
            # 引擎单例绑定本事件循环——退出前显式释放，避免跨 loop 关闭告警
            from app.db.session import get_engine

            try:
                await get_engine().dispose()
            except Exception:  # noqa: BLE001 —— 释放失败不影响判定
                pass

    try:
        user_id, stats, rows = asyncio.run(_run_all())
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 —— 运行面失败单列退出码（不伪装成红牌）
        print(f"探针运行失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    summary = aggregate(rows)
    meta = {
        "probe": probe.get("probe"),
        "probe_version": probe.get("probe_version"),
        "executed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "env_file": str(env_path.relative_to(REPO)) if env_path.is_relative_to(REPO) else str(env_path),
        "database": database,
        "user_id": user_id,
        **stats,
        "stoplist_size": len(stoplist),
        "chain": probe.get("chain"),
        "verdict_proxy": probe.get("verdict_proxy"),
    }
    result = {"meta": meta, "summary": summary}
    print(render(summary, meta))

    if args.jsonl_out:
        out = Path(args.jsonl_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
            encoding="utf-8",
        )
        print(f"jsonl_out={args.jsonl_out} rows={len(rows)}")
    if args.summary_out:
        out = Path(args.summary_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        print(f"summary_out={args.summary_out}")

    breached = any(value in ("FAIL", "OPEN") for value in summary["gates"].values())
    return 2 if breached else 0


if __name__ == "__main__":
    sys.exit(main())
