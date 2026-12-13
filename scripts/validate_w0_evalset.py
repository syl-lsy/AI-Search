#!/usr/bin/env python3
"""W0 检索质量评测集校验器（world.run 门禁用）。

校验对象：docs/evals/retrieval-quality-w0-20261212.csv
调研依据：docs/research/retrieval-quality-optimization-20261209.md §评测层（工单 W0：
60~100 题、分意图分层、每层 ≥8、三切片 + 字面噪声负样本、期望锚点取自库面真实 chunk）。

校验面（全过 exit 0；任一失败 exit 1；环境性失败 exit 2）：
  1. 行数 ∈ [60, 100]；
  2. 分层覆盖：意图层数 ≥6，且每层题数 ≥8；
  3. 字段完备：七列齐、qid 唯一且非空、query 非空、id 列表字段逐项为合法 UUID、
     expected 与 support 无交集、notes 非空；
  4. 负样本纪律（字面噪声负样本单列计数）：intent=negative 行 expected 必须为空、
     trap_doc_ids 必须非空；非负样本行 expected 必须非空；
  5. 期望锚点在库可解析（只读 dev 库、全部参数绑定）：
     expected/support chunk id 必须存在且所属文档 status='ready'（检索可见面）；
     trap_doc_ids 必须存在且 status='ready'；
  6. 分层专项：multi_chunk 层每题 expected ≥2（多块支持口径）；appearance 层每题
     至少一个 expected chunk 落在 image caption（meta.image_id）或 外观/照片/对比图
     标题链上。

用法（仓库根目录）：
  uv run --package search-api python scripts/validate_w0_evalset.py \
      [--csv docs/evals/retrieval-quality-w0-20261212.csv] [--env .env]

凭据纪律：DB 凭据只从 --env 文件读入进程，绝不打印。
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import pathlib
import sys
import uuid
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_CSV = ROOT / "docs" / "evals" / "retrieval-quality-w0-20261212.csv"

COLUMNS = ("qid", "query", "intent", "expected_chunk_ids", "support_chunk_ids", "trap_doc_ids", "notes")
NEGATIVE_INTENT = "negative"
MIN_TOTAL, MAX_TOTAL = 60, 100
MIN_INTENTS = 6
MIN_PER_INTENT = 8
APPEARANCE_HEADING_MARKS = ("外观", "照片", "对比图")


class ValidationError(Exception):
    pass


class EnvError(Exception):
    pass


def parse_id_list(raw: str) -> list[str]:
    return [x.strip() for x in raw.split(";") if x.strip()]


def is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


def load_rows(path: pathlib.Path) -> list[dict]:
    if not path.is_file():
        raise ValidationError(f"评测集不存在: {path}")
    with path.open(newline="") as f:
        reader = csv.reader(f)
        rows = [r for r in reader if r and any(c.strip() for c in r)]
    if not rows:
        raise ValidationError("评测集为空")
    header = [c.strip() for c in rows[0]]
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        raise ValidationError(f"表头缺列: {missing}（实际表头={header}）")
    if header != list(COLUMNS):
        raise ValidationError(f"表头列序与契约不符: {header}（期望 {list(COLUMNS)}）")
    idx = {name: header.index(name) for name in COLUMNS}

    parsed: list[dict] = []
    seen: set[str] = set()
    failures: list[str] = []
    for line_no, row in enumerate(rows[1:], start=2):
        where = f"L{line_no}"
        if len(row) != len(header):
            failures.append(f"{where}: 字段数 {len(row)} != {len(header)}")
            continue
        qid = row[idx["qid"]].strip()
        query = row[idx["query"]].strip()
        intent = row[idx["intent"]].strip()
        notes = row[idx["notes"]].strip()
        expected = parse_id_list(row[idx["expected_chunk_ids"]])
        support = parse_id_list(row[idx["support_chunk_ids"]])
        trap_docs = parse_id_list(row[idx["trap_doc_ids"]])

        if not qid:
            failures.append(f"{where}: qid 为空")
            continue
        if qid in seen:
            failures.append(f"{where}: qid 重复 {qid}")
        seen.add(qid)
        if not query:
            failures.append(f"{where}({qid}): query 为空")
        if not intent:
            failures.append(f"{where}({qid}): intent 为空")
        if not notes:
            failures.append(f"{where}({qid}): notes 为空")

        for field, ids in (("expected_chunk_ids", expected), ("support_chunk_ids", support), ("trap_doc_ids", trap_docs)):
            bad = [x for x in ids if not is_uuid(x)]
            if bad:
                failures.append(f"{where}({qid}): {field} 含非法 UUID: {bad}")
        if intent == NEGATIVE_INTENT:
            if expected:
                failures.append(f"{where}({qid}): 负样本行不得有 expected_chunk_ids")
            if not trap_docs:
                failures.append(f"{where}({qid}): 负样本行 trap_doc_ids 必须非空（噪声判定面）")
        else:
            if not expected:
                failures.append(f"{where}({qid}): 非负样本行 expected_chunk_ids 必须非空")
        overlap = sorted(set(expected) & set(support))
        if overlap:
            failures.append(f"{where}({qid}): expected∩support 非空: {overlap}")
        if intent == "multi_chunk" and len(set(expected)) < 2:
            failures.append(f"{where}({qid}): multi_chunk 层 expected 必须 ≥2 个答案块")

        parsed.append(
            {
                "line": line_no,
                "qid": qid,
                "query": query,
                "intent": intent,
                "expected": expected,
                "support": support,
                "trap_docs": trap_docs,
                "notes": notes,
            }
        )
    if failures:
        raise ValidationError("字段完备性失败:\n  " + "\n  ".join(failures))
    return parsed


def check_stratification(rows: list[dict]) -> str:
    total = len(rows)
    if not (MIN_TOTAL <= total <= MAX_TOTAL):
        raise ValidationError(f"行数 {total} 超出 [{MIN_TOTAL}, {MAX_TOTAL}]")
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["intent"]] = counts.get(r["intent"], 0) + 1
    if len(counts) < MIN_INTENTS:
        raise ValidationError(f"意图层 {len(counts)} 个 < {MIN_INTENTS}: {sorted(counts)}")
    thin = {k: v for k, v in counts.items() if v < MIN_PER_INTENT}
    if thin:
        raise ValidationError(f"每层 ≥{MIN_PER_INTENT} 不满足: {thin}")
    negatives = counts.get(NEGATIVE_INTENT, 0)
    return (
        f"total={total} intents={len(counts)} {dict(sorted(counts.items()))}"
        f" | negative_count={negatives} positive_count={total - negatives}"
    )


async def fetch_anchor_meta(chunk_ids: list[str], doc_ids: list[str], env: dict[str, str]) -> tuple[dict[str, dict[str, Any]], dict[str, bool]]:
    """只读解析锚点。chunk 行返回所属文档 ready 状态+image 标记+标题链；doc 行返回 ready 状态。

    全部参数绑定；凭据绝不打印。
    """
    import asyncpg

    conn = await asyncpg.connect(
        host=env.get("DB_HOST", "127.0.0.1"),
        port=int(env.get("DB_PORT", "15432")),
        user=env.get("DB_USER", ""),
        password=env.get("DB_PASSWORD", ""),
        database=env.get("DB_NAME", ""),
    )
    try:
        chunk_rows = await conn.fetch(
            """
            SELECT c.id,
                   c.kb_doc_id,
                   (d.status = 'ready') AS doc_ready,
                   (c.meta ? 'image_id') AS is_image,
                   array_to_string(ARRAY(SELECT jsonb_array_elements_text(c.meta->'heading_path')), ' › ') AS heading
            FROM kb_chunks c
            JOIN kb_documents d ON d.id = c.kb_doc_id
            WHERE c.id = ANY($1::uuid[])
            """,
            chunk_ids,
        )
        doc_rows = await conn.fetch(
            "SELECT id, (status = 'ready') AS doc_ready FROM kb_documents WHERE id = ANY($1::uuid[])",
            doc_ids,
        )
        chunk_meta = {
            str(r["id"]): {
                "kb_doc_id": str(r["kb_doc_id"]),
                "doc_ready": r["doc_ready"],
                "is_image": r["is_image"],
                "heading": r["heading"] or "",
            }
            for r in chunk_rows
        }
        doc_ready = {str(r["id"]): bool(r["doc_ready"]) for r in doc_rows}
        return chunk_meta, doc_ready
    finally:
        await conn.close()


def load_env(path: pathlib.Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        raise EnvError(f"--env 文件不存在: {path}")
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env.setdefault(k.strip(), v.strip().strip("'\""))
    required = ("DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD", "DB_NAME")
    missing = [k for k in required if not env.get(k)]
    if missing:
        raise EnvError(f"--env 缺少 DB_* 键: {missing}")
    return env


def check_anchors_db(rows: list[dict], env: dict[str, str]) -> str:
    chunk_ids = sorted({c for r in rows for c in (r["expected"] + r["support"])})
    doc_ids = sorted({d for r in rows for d in r["trap_docs"]})
    try:
        chunk_meta, doc_ready = asyncio.run(fetch_anchor_meta(chunk_ids, doc_ids, env))
    except Exception as exc:
        raise EnvError(f"DB 只读连接失败: {exc!r}") from exc

    failures: list[str] = []
    missing_chunks = [c for c in chunk_ids if c not in chunk_meta]
    if missing_chunks:
        failures.append(f"chunk 锚点在库不存在 {len(missing_chunks)} 个: {missing_chunks[:5]}{'...' if len(missing_chunks) > 5 else ''}")
    not_ready = sorted({c for c, m in chunk_meta.items() if not m["doc_ready"]})
    if not_ready:
        failures.append(f"chunk 锚点所属文档非 ready {len(not_ready)} 个: {not_ready[:5]}{'...' if len(not_ready) > 5 else ''}")
    missing_docs = [d for d in doc_ids if d not in doc_ready]
    if missing_docs:
        failures.append(f"trap_doc_ids 在库不存在 {len(missing_docs)} 个: {missing_docs}")
    trap_not_ready = sorted(d for d, ok in doc_ready.items() if not ok)
    if trap_not_ready:
        failures.append(f"trap 文档非 ready（不构成检索可见噪声面）: {trap_not_ready}")
    if failures:
        raise ValidationError("期望锚点在库可解析失败:\n  " + "\n  ".join(failures))

    # 分层专项：appearance 层锚点必须可解释为视觉/外观面（caption 或 外观/照片/对比图 标题链）
    appearance_fail: list[str] = []
    for r in rows:
        if r["intent"] != "appearance":
            continue
        ok = any(
            chunk_meta[c]["is_image"] or any(mark in chunk_meta[c]["heading"] for mark in APPEARANCE_HEADING_MARKS)
            for c in r["expected"]
            if c in chunk_meta
        )
        if not ok:
            appearance_fail.append(f"{r['qid']}: expected 锚点均非 image caption 且标题链无外观/照片/对比图标记")
    if appearance_fail:
        raise ValidationError("appearance 层锚点形态校验失败:\n  " + "\n  ".join(appearance_fail))

    n_image = sum(1 for m in chunk_meta.values() if m["is_image"])
    return f"chunks_checked={len(chunk_ids)} (image_caption={n_image}) trap_docs_checked={len(doc_ids)}"


def main() -> int:
    parser = argparse.ArgumentParser(description="W0 检索质量评测集校验器")
    parser.add_argument("--csv", default=str(DEFAULT_CSV), help="评测集 CSV 路径")
    parser.add_argument("--env", default=".env", help="DB_* 环境变量文件（只读校验用）")
    args = parser.parse_args()

    csv_path = pathlib.Path(args.csv)
    try:
        rows = load_rows(csv_path)
    except ValidationError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1

    print(f"[1/4] 字段完备 PASS: rows={len(rows)}")
    try:
        strat = check_stratification(rows)
    except ValidationError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    print(f"[2/4] 分层覆盖 PASS: {strat}")
    print("[3/4] 负样本纪律 PASS: negative 单列计数见 [2/4] negative_count")

    try:
        env = load_env(pathlib.Path(args.env))
    except EnvError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 2
    try:
        anchor = check_anchors_db(rows, env)
    except ValidationError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    except EnvError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 2
    print(f"[4/4] 锚点在库可解析 PASS: {anchor}")
    print(f"OK 评测集校验全过: {csv_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
