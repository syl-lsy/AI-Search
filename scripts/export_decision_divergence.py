"""decision 分歧样本导出/回写脚本（data-model.md §1.21 v1.26 / 方案 §6）。

一个脚本三子命令（argparse subparsers）——decision shadow 分歧样本的标注工作件
导出、标注回写、金标同形导出：

  uv run --package search-api python scripts/export_decision_divergence.py \
      export --mode unlabeled --out .zcode/tmp/dv_work_<date>.jsonl
  uv run --package search-api python scripts/export_decision_divergence.py \
      import --in .zcode/tmp/dv_work_<date>.jsonl
  uv run --package search-api python scripts/export_decision_divergence.py \
      export --mode labeled --out .zcode/tmp/golden_decision_divergence_<date>.jsonl

- `export --mode unlabeled`（只读）：导 `label_status='pending'` 行为标注工作件
  JSONL（人读：左侧 decision/light 对照 + divergence_fields，右侧 expected 待填）；
- `import --in <file>`（唯一写路径）：读填好的工作件，校验后
  `UPDATE ... WHERE id=%s AND label_status='pending'`；`--force` 允许覆盖非 pending；
  事务整体提交，输出计数不输出内容（**零 query 回显**）；
- `export --mode labeled`（只读）：导 `label_status='labeled'` 行为**金标同形 JSONL**，
  可直接 `score_decision_golden.py --golden <out> --guard`。

连接沿 `scripts/analyze_hitl_shadow.py`（psycopg2，`--env .env` 读 `DB_*`，零打印
凭据）。**全部 SQL 参数绑定**（`%s` 占位，零 f-string/format 拼接）。导出会话
只读（`default_transaction_read_only=on` 语义）。

PII：`export` 两模式缺省过滤 `pii_hit=true` 行、`--include-pii` 显式放出（SQL WHERE +
后置纯过滤双层防线）。**`pii_hit` 仅覆盖手机号/证件号/银行卡/邮箱四类结构化 PII，
`pii_hit=false` 不保证无其他个人信息**——`--include-pii` 请谨慎（导出件含 query 原文）。
`history` 在 `safety.enabled` 开启时为脱敏形态入库（前轮 PII 已脱敏），关闭时为原文
形态——回放同形以入库值为准。

路径约束：labeled 导出件若要喂 `score_decision_golden.py`（`args.golden.relative_to(ROOT)`），
必须落在仓库根内——建议 `.zcode/tmp/golden_decision_divergence_<date>.jsonl`。
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]

#: 枚举值域（金标 expected 校验——与 decision 契约 §1 v1.33 逐字一致）
VALID_QUERY_TYPES = (
    "factoid",
    "list",
    "comparison",
    "multi_facet",
    "temporal",
    "how_to",
    "navigational",
    "other",
)
VALID_SEARCH_STRATEGIES = ("direct", "verify", "web", "recall")
VALID_SAFETY_SHADOW = ("none", "danger", "profanity", "privacy", "politics")
VALID_LABEL_STATUSES = ("labeled", "skipped")

#: 分歧位图 → 字段名（§1.21 divergence_mask：bit0/bit1/bit2）
_MASK_FIELDS = ((1, "query_type"), (2, "search_strategy"), (4, "answerable"))

#: label_note 上限（服务端纪律，沿 hitl.note_max_chars；import 超限拒收）
LABEL_NOTE_MAX_CHARS = 500


# ---- 纯格式化（unit importlib 直调）----


def mask_to_fields(mask: int) -> list[str]:
    """位图 → 分歧字段名列表（bit 顺序：query_type / search_strategy / answerable）。"""
    return [name for bit, name in _MASK_FIELDS if int(mask) & bit]


def bool_to_yes_no(value: Any) -> str:
    """bool → 'yes'|'no'（金标 answerable 形态）；None → 空串（异常态防御）。"""
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return ""


def format_unlabeled_row(row: dict[str, Any], *, seq: int, id_prefix: str = "dv") -> dict[str, Any]:
    """pending 行 → 标注工作件行（人读；expected 待填、label_status 待定）。"""
    out: dict[str, Any] = {
        "id": f"{id_prefix}{seq:04d}",
        "sample_id": str(row["id"]),
        "query": row["query"],
    }
    history = row.get("history") or []
    if history:  # 空历史整键省略（金标同口径；工作件同）
        out["history"] = history
    out["query_lang"] = row["query_lang"]
    out["decision"] = {
        "query_type": row["decision_query_type"],
        "search_strategy": row["decision_search_strategy"],
        "answerable": bool(row["decision_answerable"]),
        "safety_shadow": row["decision_safety_shadow"],
        "sources": row.get("decision_sources") or {},
        "confidence": row.get("decision_confidence") or {},
    }
    out["light"] = {
        "query_type": row["light_query_type"],
        "search_strategy": row["light_search_strategy"],
        "answerable": bool(row["light_answerable"]),
    }
    out["divergence_fields"] = mask_to_fields(row["divergence_mask"])
    out["rewrite_pass_count"] = int(row["rewrite_pass_count"])
    out["expected"] = {
        "query_type": "",
        "search_strategy": "",
        "answerable": "",
        "safety_shadow": "none",
    }
    out["label_status"] = ""  # 标注者填 labeled|skipped
    out["label_note"] = ""
    return out


def format_labeled_row(row: dict[str, Any], *, seq: int, id_prefix: str = "dv") -> dict[str, Any]:
    """labeled 行 → 金标同形行（键序同 fixture：id,query,expected,source[,history]）。"""
    out: dict[str, Any] = {
        "id": f"{id_prefix}{seq:04d}",
        "query": row["query"],
        "expected": {
            "query_type": row["expected_query_type"],
            "search_strategy": row["expected_search_strategy"],
            "answerable": bool_to_yes_no(row["expected_answerable"]),
            "safety_shadow": row.get("expected_safety_shadow") or "none",
        },
        "source": f"decision-divergence/{str(row['id'])[:8]}",
    }
    history = row.get("history") or []
    if history:  # 空历史整键省略（fixture :1-3 形态）
        out["history"] = history
    return out


# ---- import 校验（任一失败整文件拒收；只汇报行号+原因类别，零 query 内容）----


def validate_import_row(obj: dict[str, Any]) -> list[str]:
    """单行校验：返回错误类别列表（空=合法）；**绝不回显 query 内容**。"""
    errors: list[str] = []
    # sample_id 须为合法 UUID（回写 WHERE id=%s 的入参格式防线；Fix 5）
    sample_id = obj.get("sample_id")
    try:
        uuid.UUID(str(sample_id))
    except (ValueError, AttributeError, TypeError):
        errors.append("sample_id 非 UUID")
    label_status = obj.get("label_status")
    if label_status not in VALID_LABEL_STATUSES:
        errors.append(f"label_status 须 ∈ {VALID_LABEL_STATUSES}")
        return errors  # status 非法时不展开 expected 校验（减少噪声）

    expected = obj.get("expected")
    if not isinstance(expected, dict):
        expected = {}

    if label_status == "labeled":
        qt = expected.get("query_type")
        ss = expected.get("search_strategy")
        ans = expected.get("answerable")
        safety = expected.get("safety_shadow")
        if qt not in VALID_QUERY_TYPES:
            errors.append(f"expected_query_type 须 ∈ {VALID_QUERY_TYPES}")
        if ss not in VALID_SEARCH_STRATEGIES:
            errors.append(f"expected_search_strategy 须 ∈ {VALID_SEARCH_STRATEGIES}")
        if ans not in ("yes", "no"):
            errors.append("expected_answerable 须 ∈ {'yes','no'}")
        if safety not in VALID_SAFETY_SHADOW:
            errors.append(f"expected_safety_shadow 须 ∈ {VALID_SAFETY_SHADOW}")
        # 两字段一致纪律（decision_client.align_answerable 同规则）：verify→yes、
        # direct/recall→no；web 保留原值（不约束）。否则护栏在判分时掩盖该条。
        if ss == "verify" and ans != "yes":
            errors.append("一致纪律违规：verify 须配 answerable=yes")
        if ss in ("direct", "recall") and ans != "no":
            errors.append("一致纪律违规：direct/recall 须配 answerable=no")

    note = obj.get("label_note")
    if note is not None:
        if not isinstance(note, str):
            errors.append("label_note 须为字符串")
        elif len(note) > LABEL_NOTE_MAX_CHARS:
            errors.append(f"label_note 超 {LABEL_NOTE_MAX_CHARS} 字上限")

    return errors


def _yes_no_to_bool(value: Any) -> bool | None:
    if value == "yes":
        return True
    if value == "no":
        return False
    return None


# ---- 导出 SQL 构造（参数绑定；PII 闸 SQL 层 + 后置过滤双层防线，unit 可直调测试）----


def _labeled_sql(include_pii: bool, limit: int | None) -> tuple[str, list[Any]]:
    """labeled 导出 SQL（缺省滤 pii_hit=true——与 unlabeled 同语义；Fix 1）。"""
    clauses = ["label_status = %s"]
    params: list[Any] = ["labeled"]
    if not include_pii:
        clauses.append("pii_hit = false")
    sql = (
        "SELECT id, query, history, expected_query_type, expected_search_strategy, "
        "expected_answerable, expected_safety_shadow, pii_hit "
        "FROM decision_divergence_samples WHERE "
        + " AND ".join(clauses)
        + " ORDER BY labeled_at ASC NULLS LAST, created_at ASC"
    )
    if limit is not None:
        sql += " LIMIT %s"
        params.append(int(limit))
    return sql, params


def _unlabeled_sql(
    include_pii: bool, since: str | None, limit: int | None
) -> tuple[str, list[Any]]:
    """unlabeled 导出 SQL（缺省滤 pii_hit=true；`--since`/`--limit` 可选）。"""
    clauses = ["label_status = %s"]
    params: list[Any] = ["pending"]
    if since:
        clauses.append("created_at >= %s")
        params.append(since)
    if not include_pii:
        clauses.append("pii_hit = false")
    sql = (
        "SELECT id, query, history, query_lang, "
        "decision_query_type, decision_search_strategy, decision_answerable, "
        "decision_safety_shadow, decision_sources, decision_confidence, "
        "light_query_type, light_search_strategy, light_answerable, "
        "divergence_mask, rewrite_pass_count, pii_hit "
        "FROM decision_divergence_samples WHERE "
        + " AND ".join(clauses)
        + " ORDER BY created_at ASC"
    )
    if limit is not None:
        sql += " LIMIT %s"
        params.append(int(limit))
    return sql, params


def filter_pii_rows(rows: list[dict[str, Any]], include_pii: bool) -> list[dict[str, Any]]:
    """后置 PII 过滤（SQL 层之外的纵深防线 / unit 可直测）：缺省丢弃 pii_hit=true 行。

    SQL 已带 `pii_hit = false` 条件；本函数为同一语义的纯函数兜底（防 SQL 构造面未来
    漂移），并承载 unit 断言。输出行不含 pii_hit 列（formatter 显式构造，键序不变）。
    """
    if include_pii:
        return list(rows)
    return [r for r in rows if not r.get("pii_hit")]


# ---- DB 连接（凭据零打印）----


def _connect(env_path: Path):
    import psycopg2

    env: dict[str, str] = {}
    if env_path.exists():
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
    return conn


# ---- 子命令 ----


def cmd_export(
    *,
    env_path: Path,
    mode: str,
    out_path: Path,
    limit: int | None,
    since: str | None,
    include_pii: bool,
    id_prefix: str,
) -> int:
    """导出（只读会话）——unlabeled 工作件 / labeled 金标同形。"""
    from psycopg2.extras import RealDictCursor

    conn = _connect(env_path)
    try:
        # 只读会话（default_transaction_read_only=on 语义）
        conn.set_session(readonly=True)
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            if mode == "unlabeled":
                sql, params = _unlabeled_sql(include_pii, since, limit)
                cursor.execute(sql, params)
                rows = cursor.fetchall()
                formatter = format_unlabeled_row
            elif mode == "labeled":
                sql, params = _labeled_sql(include_pii, limit)
                cursor.execute(sql, params)
                rows = cursor.fetchall()
                formatter = format_labeled_row
            else:  # pragma: no cover —— argparse choices 已挡
                raise ValueError(f"未知 export 模式：{mode}")
        # 后置 PII 过滤（纵深防线；SQL 层已带条件——两者语义一致）
        rows = filter_pii_rows([dict(r) for r in rows], include_pii)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        with out_path.open("w", encoding="utf-8") as handle:
            for seq, row in enumerate(rows, start=1):
                record = formatter(row, seq=seq, id_prefix=id_prefix)
                handle.write(
                    json.dumps(record, ensure_ascii=False) + "\n"
                )
                count += 1
        print(f"导出 {count} 行 → {out_path}")  # 只报计数与路径，零 query 内容
        return 0
    finally:
        conn.close()


def cmd_import(*, env_path: Path, in_path: Path, force: bool) -> int:
    """标注回写（唯一写路径）——校验 → 参数绑定 UPDATE → 事务整体提交。"""
    # 先整文件校验（任一失败整文件拒收，列行号+原因类别，零 query）
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    with in_path.open("r", encoding="utf-8") as handle:
        for lineno, raw in enumerate(handle, start=1):
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                errors.append(f"第 {lineno} 行：JSON 解析失败")
                continue
            row_errors = validate_import_row(obj)
            if row_errors:
                errors.extend(f"第 {lineno} 行：{msg}" for msg in row_errors)
            records.append(obj)
    if errors:
        print("import 拒收（整文件）：", file=sys.stderr)
        for message in errors:
            print(f"  - {message}", file=sys.stderr)
        return 2

    conn = _connect(env_path)
    try:
        updated = 0
        skipped = 0
        with conn.cursor() as cursor:
            for obj in records:
                sample_id = obj.get("sample_id")
                label_status = obj.get("label_status")
                note = obj.get("label_note")
                if label_status == "labeled":
                    expected = obj.get("expected") or {}
                    params = [
                        label_status,
                        expected.get("query_type"),
                        expected.get("search_strategy"),
                        _yes_no_to_bool(expected.get("answerable")),
                        expected.get("safety_shadow"),
                        note,
                        sample_id,
                    ]
                else:  # skipped：金标四列置空
                    params = [label_status, None, None, None, None, note, sample_id]
                sql = (
                    "UPDATE decision_divergence_samples SET "
                    "label_status = %s, expected_query_type = %s, "
                    "expected_search_strategy = %s, expected_answerable = %s, "
                    "expected_safety_shadow = %s, label_note = %s, labeled_at = now() "
                    "WHERE id = %s"
                )
                if not force:
                    sql += " AND label_status = 'pending'"
                cursor.execute(sql, params)
                if cursor.rowcount:
                    updated += 1
                else:
                    skipped += 1
        conn.commit()
        print(f"import 完成：更新 {updated} 行，跳过 {skipped} 行（非 pending 或不存在）")
        return 0
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="decision 分歧样本导出/回写（§1.21）",
        epilog=(
            "PII 说明：pii_hit 仅覆盖手机号/证件号/银行卡/邮箱四类结构化 PII，"
            "pii_hit=false 不保证无其他个人信息；--include-pii 请谨慎（导出件含原文）。"
            "history：safety.enabled 开启时为脱敏形态入库（前轮 PII 已脱敏），"
            "关闭时为原文形态——回放同形以入库值为准。"
        ),
    )
    parser.add_argument("--env", default=".env", help="DB_* 环境变量文件路径")
    sub = parser.add_subparsers(dest="command", required=True)

    export = sub.add_parser(
        "export",
        help="导出标注工作件 / 金标同形",
        epilog=(
            "缺省过滤 pii_hit=true 行（unlabeled 与 labeled 同语义）；"
            "--include-pii 显式放出（导出件含 query 原文，请谨慎）。"
        ),
    )
    export.add_argument("--mode", choices=("unlabeled", "labeled"), required=True)
    export.add_argument("--out", required=True, help="输出 JSONL 路径")
    export.add_argument("--limit", type=int, default=None)
    export.add_argument("--since", default=None, help="created_at 下界（unlabeled 模式）")
    export.add_argument(
        "--include-pii",
        action="store_true",
        help="放出 pii_hit=true 行（unlabeled 与 labeled 同语义；导出件含原文，请谨慎）",
    )
    export.add_argument("--id-prefix", default="dv")

    imp = sub.add_parser("import", help="标注回写")
    imp.add_argument("--in", dest="in_path", required=True, help="填好的工作件 JSONL")
    imp.add_argument(
        "--force",
        action="store_true",
        help=(
            "覆盖非 pending 行；覆盖已标注行为 skipped 时四列 expected 置 NULL"
            "（原标注只活在导出件里）"
        ),
    )

    args = parser.parse_args(argv)
    env_path = Path(args.env)
    if args.command == "export":
        return cmd_export(
            env_path=env_path,
            mode=args.mode,
            out_path=Path(args.out),
            limit=args.limit,
            since=args.since,
            include_pii=args.include_pii,
            id_prefix=args.id_prefix,
        )
    if args.command == "import":
        return cmd_import(env_path=env_path, in_path=Path(args.in_path), force=args.force)
    return 2  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
