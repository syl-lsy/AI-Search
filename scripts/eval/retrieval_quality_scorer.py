#!/usr/bin/env python3
"""W0 检索质量评测集评分器（只算分，不跑检索）。

评测集：docs/evals/retrieval-quality-w0-20261212.csv
调研依据：docs/research/retrieval-quality-optimization-20261209.md §评测层（工单 W0）——
现役黄金集 98/100 是「单锚点 + 融合后窗口」口径，对三类失败模式（跨文档字面噪声 /
caption 竞争排序缺口 / 同节不同块）是盲的；本评分器服务其分意图、判到 rerank 之后的
验收口径，为 W1/W2/W3/W5/W8 等工单提供改动可见性。

输入（--results JSONL，每行一个 JSON 对象）：
  {"qid": "w0-001", "ranked_chunk_ids": ["<chunk uuid>", ...]}
  - ranked_chunk_ids = 该题 rerank 之后序位的候选 chunk_id 列表（列表下标即序位，
    下标 0 = 第 1 位）；序位只取前 10 参与计分（@10 口径）。
  - 允许空列表（该题按全 miss 计分）。

评分口径（与调研报告 §6 对齐）：
  - 分级标签：expected_chunk_ids=答案块（rel=2）；support_chunk_ids=支持块（rel=1）。
  - NDCG@10：分级增益 DCG=Σ rel_i/log2(i+1)（i 从 1 计），IDCG 取全部标签理想排序。
  - MRR@10：第一个答案块（rel=2）出现在前 10 的倒数位次；无则 0。
  - Recall@10：|（答案块∪支持块）∩top10| / |答案块∪支持块|。
  - AnswerRecall@10：|答案块∩top10| / |答案块|（单锚点口径对照列，用于和现役黄金
    集口径搭桥）。
  - 负样本（intent=negative，expected 为空）不进以上四项分母（无相关块可召回）；
    其主指标为噪声率（报告 §8.1：负样本以噪声率为主指标）：
      noise_rate@10 = top10 中命中 trap_doc_ids 文档的候选被至少检出一个的负题占比。
    chunk→doc 归属从 dev 库只读解析（--no-db 可关，关闭时跳过噪声率并如实标注）。

用法（仓库根目录）：
  uv run --package search-api python scripts/eval/retrieval_quality_scorer.py \
      --results <jsonl 路径> [--evalset docs/evals/retrieval-quality-w0-20261212.csv] \
      [--report <json 输出路径>] [--env .env] [--no-db]

退出码：0=评分完成；1=输入非法（fail-close：qid 缺失/重复/未知、JSON 解析失败、
字段类型错）；2=环境性失败（需要噪声率但 DB 不可达）。

本评分器不发起任何检索（不调 ES / pgvector / rerank / LLM）；唯一的库访问是
只读 SELECT chunk→doc 归属，用于负样本噪声率。
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import pathlib
import sys
from collections import defaultdict

ROOT = pathlib.Path(__file__).resolve().parents[2]

DEFAULT_EVALSET = ROOT / "docs" / "evals" / "retrieval-quality-w0-20261212.csv"

#: 评测集列（validator 为唯一完备性权威；此处只声明评分所需最小面）
REQUIRED_COLUMNS = ("qid", "query", "intent", "expected_chunk_ids", "support_chunk_ids", "trap_doc_ids", "notes")
NEGATIVE_INTENT = "negative"
K = 10
REL_ANSWER = 2
REL_SUPPORT = 1


class InputError(Exception):
    """fail-close：评测集或结果文件非法。"""


class EnvError(Exception):
    """环境性失败：DB 不可达等。"""


# ---------------------------------------------------------------- 输入解析
def parse_id_list(raw: str) -> list[str]:
    return [x.strip() for x in raw.split(";") if x.strip()]


def load_evalset(path: pathlib.Path) -> list[dict]:
    if not path.is_file():
        raise InputError(f"评测集不存在: {path}")
    with path.open(newline="") as f:
        reader = csv.reader(f)
        rows = [r for r in reader if r and any(cell.strip() for cell in r)]
    if not rows:
        raise InputError("评测集为空")
    header = [c.strip() for c in rows[0]]
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise InputError(f"评测集缺列: {missing}")
    idx = {name: header.index(name) for name in REQUIRED_COLUMNS}
    items: list[dict] = []
    seen: set[str] = set()
    for line_no, row in enumerate(rows[1:], start=2):
        if len(row) < len(header):
            raise InputError(f"第 {line_no} 行字段数 {len(row)} < 表头 {len(header)}")
        qid = row[idx["qid"]].strip()
        if not qid:
            raise InputError(f"第 {line_no} 行 qid 为空")
        if qid in seen:
            raise InputError(f"qid 重复: {qid}")
        seen.add(qid)
        expected = parse_id_list(row[idx["expected_chunk_ids"]])
        support = parse_id_list(row[idx["support_chunk_ids"]])
        trap_docs = parse_id_list(row[idx["trap_doc_ids"]])
        intent = row[idx["intent"]].strip()
        is_negative = intent == NEGATIVE_INTENT
        if not expected and not is_negative:
            raise InputError(f"{qid}: 非负样本题 expected_chunk_ids 为空")
        if is_negative and expected:
            raise InputError(f"{qid}: 负样本题不得有 expected_chunk_ids")
        overlap = set(expected) & set(support)
        if overlap:
            raise InputError(f"{qid}: expected 与 support 交集非空: {sorted(overlap)}")
        items.append(
            {
                "qid": qid,
                "intent": intent,
                "expected": expected,
                "support": support,
                "trap_docs": trap_docs,
                "negative": is_negative,
            }
        )
    return items


def load_results(path: pathlib.Path) -> dict[str, list[str]]:
    if not path.is_file():
        raise InputError(f"结果文件不存在: {path}")
    results: dict[str, list[str]] = {}
    with path.open() as f:
        for line_no, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise InputError(f"结果文件第 {line_no} 行 JSON 解析失败: {exc}") from exc
            if not isinstance(obj, dict):
                raise InputError(f"结果文件第 {line_no} 行不是 JSON 对象")
            qid = obj.get("qid")
            if not isinstance(qid, str) or not qid.strip():
                raise InputError(f"结果文件第 {line_no} 行 qid 缺失或非字符串")
            qid = qid.strip()
            if qid in results:
                raise InputError(f"结果文件 qid 重复: {qid}")
            ranked = obj.get("ranked_chunk_ids")
            if not isinstance(ranked, list) or not all(isinstance(x, str) for x in ranked):
                raise InputError(f"结果文件 {qid}: ranked_chunk_ids 必须是字符串列表")
            results[qid] = [x.strip() for x in ranked if x.strip()]
    if not results:
        raise InputError("结果文件没有任何记录")
    return results


# ---------------------------------------------------------------- 指标
def dcg(gains: list[float]) -> float:
    return sum(g / math.log2(i + 1) for i, g in enumerate(gains, start=1))


def score_question(item: dict, ranked: list[str]) -> dict:
    """单题指标。负样本只产出噪声面字段（needs_chunk_doc 填充）。"""
    top = ranked[:K]
    top_set = set(top)
    expected = set(item["expected"])
    support = set(item["support"])
    rel_in_top = [REL_ANSWER if cid in expected else (REL_SUPPORT if cid in support else 0) for cid in top]
    ideal = sorted([REL_ANSWER] * len(expected) + [REL_SUPPORT] * len(support), reverse=True)[:K]
    idcg = dcg([float(g) for g in ideal])

    out: dict = {
        "qid": item["qid"],
        "intent": item["intent"],
        "negative": item["negative"],
    }
    if idcg > 0:
        out["ndcg_at_10"] = dcg([float(g) for g in rel_in_top]) / idcg
        out["answer_recall_at_10"] = len(expected & top_set) / len(expected) if expected else None
        relevant = expected | support
        out["recall_at_10"] = len(relevant & top_set) / len(relevant)
        mrr = 0.0
        for pos, cid in enumerate(top, start=1):
            if cid in expected:
                mrr = 1.0 / pos
                break
        out["mrr_at_10"] = mrr
    else:
        # 负样本：无相关标签，四个正样本指标一律缺席（不进分母）
        out["ndcg_at_10"] = None
        out["mrr_at_10"] = None
        out["recall_at_10"] = None
        out["answer_recall_at_10"] = None
        out["top10_chunk_ids"] = top  # 供噪声判定
        out["trap_docs"] = list(item["trap_docs"])  # 供噪声判定（chunk→doc 归属比对）
    return out


def aggregate(per_q: list[dict]) -> dict:
    scored = [q for q in per_q if q["ndcg_at_10"] is not None]
    negatives = [q for q in per_q if q["negative"]]

    def mean(vals: list[float]) -> float | None:
        return sum(vals) / len(vals) if vals else None

    agg: dict = {
        "n_scored": len(scored),
        "n_negative": len(negatives),
        "ndcg_at_10": mean([q["ndcg_at_10"] for q in scored]),
        "mrr_at_10": mean([q["mrr_at_10"] for q in scored]),
        "recall_at_10": mean([q["recall_at_10"] for q in scored]),
        "answer_recall_at_10": mean(
            [q["answer_recall_at_10"] for q in scored if q["answer_recall_at_10"] is not None]
        ),
    }
    # 噪声率由调用方填充（需要 chunk→doc 归属）
    return agg


# ---------------------------------------------------------------- DB 归属（只读）
def load_env(path: pathlib.Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env.setdefault(k.strip(), v.strip().strip("'\""))
    return env


async def fetch_id_maps(chunk_ids: list[str], doc_ids: list[str], env: dict[str, str]) -> tuple[dict[str, str], set[str]]:
    """只读解析 chunk_id → kb_doc_id（负样本噪声率）+ trap 文档 id 存在性。

    绝不打印凭据；全部参数绑定。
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
            "SELECT id, kb_doc_id FROM kb_chunks WHERE id = ANY($1::uuid[])",
            chunk_ids,
        )
        doc_rows = await conn.fetch(
            "SELECT id FROM kb_documents WHERE id = ANY($1::uuid[])",
            doc_ids,
        )
        chunk_doc = {str(r["id"]): str(r["kb_doc_id"]) for r in chunk_rows}
        doc_exists = {str(r["id"]) for r in doc_rows}
        return chunk_doc, doc_exists
    finally:
        await conn.close()


def compute_noise(negatives: list[dict], chunk_doc: dict[str, str]) -> dict:
    """负样本噪声判定：top10 任一候选 chunk 归属 trap_doc_ids 即噪声命中。"""
    hits = []
    for q in negatives:
        trap = set(q.get("trap_docs", []))
        top = q.get("top10_chunk_ids", [])
        hit_chunks = [c for c in top if chunk_doc.get(c) in trap]
        unresolved = [c for c in top if c not in chunk_doc]
        q["noise_hit_at_10"] = bool(hit_chunks)
        q["noise_hit_chunks"] = hit_chunks
        q["unresolved_chunk_ids"] = unresolved
        hits.append(q["noise_hit_at_10"])
    return {"noise_rate_at_10": (sum(hits) / len(hits)) if hits else None}


# ---------------------------------------------------------------- 主流程
def main() -> int:
    parser = argparse.ArgumentParser(description="W0 检索质量评测集评分器（只算分不跑检索）")
    parser.add_argument("--results", required=True, help="每题 rerank 后序位候选 chunk_id 列表 JSONL")
    parser.add_argument("--evalset", default=str(DEFAULT_EVALSET), help="W0 评测集 CSV")
    parser.add_argument("--report", help="评分 JSON 输出路径（缺省只打印）")
    parser.add_argument("--env", default=".env", help="DB_* 环境变量文件（负样本噪声率用；只读）")
    parser.add_argument("--no-db", action="store_true", help="跳过噪声率（不做 chunk→doc 归属解析）")
    args = parser.parse_args()

    evalset_path = pathlib.Path(args.evalset)
    try:
        items = load_evalset(evalset_path)
    except InputError as exc:
        print(f"[FAIL] 评测集非法: {exc}", file=sys.stderr)
        return 1
    by_qid = {item["qid"]: item for item in items}

    try:
        results = load_results(pathlib.Path(args.results))
    except InputError as exc:
        print(f"[FAIL] 结果文件非法: {exc}", file=sys.stderr)
        return 1

    missing = sorted(set(by_qid) - set(results))
    unknown = sorted(set(results) - set(by_qid))
    if missing:
        print(f"[FAIL] 结果文件缺题 {len(missing)} 个: {missing[:5]}{'...' if len(missing) > 5 else ''}", file=sys.stderr)
        return 1
    if unknown:
        print(f"[FAIL] 结果文件含未知 qid {len(unknown)} 个: {unknown[:5]}{'...' if len(unknown) > 5 else ''}", file=sys.stderr)
        return 1

    per_q = [score_question(by_qid[qid], results[qid]) for qid in by_qid]
    overall = aggregate(per_q)

    by_intent: dict[str, list[dict]] = defaultdict(list)
    for q in per_q:
        by_intent[q["intent"]].append(q)
    intent_agg = {intent: aggregate(qs) for intent, qs in sorted(by_intent.items())}

    db_note = None
    if args.no_db:
        db_note = "noise_rate skipped (--no-db): chunk→doc 归属未解析"
    else:
        neg_top = {c for q in per_q if q["negative"] for c in q.get("top10_chunk_ids", [])}
        all_trap_docs = sorted({d for it in items for d in it["trap_docs"]})
        try:
            chunk_doc, doc_exists = asyncio.run(
                fetch_id_maps(sorted(neg_top), all_trap_docs, load_env(pathlib.Path(args.env)))
            )
        except Exception as exc:  # 环境性失败
            print(f"[FAIL] DB 只读解析不可达（噪声率无法计算）: {exc!r}", file=sys.stderr)
            return 2
        trap_missing = sorted(set(all_trap_docs) - doc_exists)
        if trap_missing:
            print(f"[FAIL] trap_doc_ids 在库不可解析（kb_documents 无此行）: {trap_missing}", file=sys.stderr)
            return 1
        overall.update(compute_noise([q for q in per_q if q["negative"]], chunk_doc))
        for intent, agg in intent_agg.items():
            if intent == NEGATIVE_INTENT:
                agg.update(compute_noise(by_intent[intent], chunk_doc))

    report = {
        "evalset": str(evalset_path),
        "results": str(args.results),
        "k": K,
        "grading": {"answer": REL_ANSWER, "support": REL_SUPPORT},
        "overall": overall,
        "by_intent": intent_agg,
        "per_question": [
            {k: v for k, v in q.items() if k != "top10_chunk_ids"} for q in per_q
        ],
    }
    if db_note:
        report["db_note"] = db_note

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        out = pathlib.Path(args.report)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n")
        print(f"report -> {out}")

    def fmt(v: float | None) -> str:
        return f"{v:.4f}" if isinstance(v, float) else str(v)

    print(f"evalset={evalset_path} n_scored={overall['n_scored']} n_negative={overall['n_negative']}")
    print(
        f"overall  NDCG@10={fmt(overall['ndcg_at_10'])}  MRR@10={fmt(overall['mrr_at_10'])}"
        f"  Recall@10={fmt(overall['recall_at_10'])}  AnswerRecall@10={fmt(overall['answer_recall_at_10'])}"
        f"  noise_rate@10={fmt(overall.get('noise_rate_at_10'))}"
    )
    for intent, agg in intent_agg.items():
        print(
            f"{intent:<18} n={agg['n_scored']}/{agg['n_scored'] + agg['n_negative']}"
            f"  NDCG@10={fmt(agg['ndcg_at_10'])}  MRR@10={fmt(agg['mrr_at_10'])}"
            f"  Recall@10={fmt(agg['recall_at_10'])}  noise={fmt(agg.get('noise_rate_at_10'))}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
