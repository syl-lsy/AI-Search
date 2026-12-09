#!/usr/bin/env python3
"""MDQ-3 批评比 runner（评测资产，零产品代码改动）。

真管线：黄金集逐条跑现树八步抽取管线（MemoryExtractionService.run_job / chat-speed）。
装配全走真实链：start_asset_center()（Nacos 快照）+ get_memory_store_runtime().start()
（幂等 setup）+ get_session_factory()。写侧隔离：每场景合成 user（uuid4）→
namespace=("users", uid, "memories")；跑完即清（store alist+adelete；DB 五表经 ORM
select+session.delete 清除，零 SQL 字面量、参数绑定由 ORM 承担），不留评测残留。

输出 = 评测器 score 模式契约（黄金集 meta.run_output_contract）：JSONL 每行
{scenario_id, raw_candidates, written, ops, job_status, usage, ...}。
raw_candidates = memory.extract 原始模型输出（②~⑤ 门之前，供模型行为判定）。

用法（仓库根）：
  uv run --package search-api python scripts/mdq3_run_batch.py --out <path>.jsonl

前置：PG :15432 / LiteLLM :4100 / Nacos :8849 在线（compose 栈，用户自管；本脚本
不拉起不杀任何服务）。凭据全部经 settings 内部读取，零回显。
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import json
import pathlib
import sys
import uuid as uuid_module

ROOT = pathlib.Path(__file__).resolve().parent.parent
_PKG = ROOT / "apps" / "search-api"
if str(_PKG) not in sys.path:
    sys.path.insert(0, str(_PKG))

# ---- .env.test DB_ 组强注入（先于 app 导入——conftest 同款形态；值零打印零回显）----
import os  # noqa: E402 —— 延后导入承重：先注入 .env.test DB_ 组再触达 settings 单例

from dotenv import dotenv_values  # noqa: E402 —— 延后导入承重：读 .env.test/.env 的 DB_ 组须先于 app 导入

_ENV_TEST = ROOT / ".env.test"
if _ENV_TEST.exists():
    for _key, _value in dotenv_values(_ENV_TEST).items():
        if _key.startswith("DB_") and _value is not None:
            os.environ[_key] = _value


def _db_name_of(path: pathlib.Path) -> str | None:
    if not path.exists():
        return None
    return dotenv_values(path).get("DB_NAME")


# 同名守卫（conftest 同款）：测试库与开发库同名=可能误伤开发库，停手待人工裁决
_TEST_DB_NAME = os.environ.get("DB_NAME")
_DEV_DB_NAME = _db_name_of(ROOT / ".env")
if _TEST_DB_NAME and _DEV_DB_NAME and _TEST_DB_NAME == _DEV_DB_NAME:
    print("ABORT：测试库与开发库同名（误伤风险，conftest 同款守卫）——人工裁决后重跑")
    sys.exit(2)
if not _TEST_DB_NAME:
    print("ABORT：缺 .env.test 或 DB_NAME（评测批跑在测试库——开发库链头 0021 无 "
          "0022_m6_memory_p1，现树管线在开发库结构性不可跑，见交付说明）")
    sys.exit(2)

from sqlalchemy import select  # noqa: E402 —— 延后导入承重：与 app 链同批，须在测试库/开发库同名守卫之后

from app.config_center import start_asset_center  # noqa: E402 —— 延后导入承重：DB_ 组注入+同名守卫通过后才触发 settings 单例
from app.db.langgraph_store import get_memory_store_runtime  # noqa: E402 —— 延后导入承重：同上，settings 单例须读已注入的测试库 DB_
from app.db.models import MemoryEvent, MemoryExtractionJob, Thread, Turn, User  # noqa: E402 —— 延后导入承重：同上
from app.db.session import get_session_factory  # noqa: E402 —— 延后导入承重：同上，engine 绑定测试库 DB_
from app.services.memory_extraction_service import (  # noqa: E402 —— 延后导入承重：同上
    MemoryExtractionService,
    _parse_llm_json,
)

DEFAULT_GOLDEN = ROOT / "docs" / "evals" / "mdq3-extraction-golden-20261208.json"


class _CapturingService(MemoryExtractionService):
    """LLM 边界透明捕获子类：_call_llm 原样透传（零逻辑改动）+ 记录输入输出。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.llm_calls: list[dict] = []

    async def _call_llm(self, **kwargs):
        content, delta = await super()._call_llm(**kwargs)
        self.llm_calls.append(
            {"run_name": kwargs.get("run_name"), "content": content, "usage": dict(delta)}
        )
        return content, delta


def _turn_created_at(days_ago: int, task_seq: int) -> _dt.datetime:
    base = _dt.datetime.now(_dt.UTC) - _dt.timedelta(days=int(days_ago))
    return base + _dt.timedelta(seconds=int(task_seq))


async def _cleanup(session_factory, store, user_id: str) -> list[str]:
    """评测残留清理：store namespace 先清（含 superseded），再 DB 五表 ORM 清除。

    零 SQL 字面量：SQLAlchemy ORM select + session.delete（参数绑定由 ORM 承担）。
    清理失败如实上报（fail-close：残留可见），不静默。"""
    removed: list[str] = []
    ns = ("users", user_id, "memories")
    try:
        items = await store.asearch(ns, limit=1000)
        for item in items:
            await store.adelete(ns, item.key)
        removed.append(f"store:{len(items)}")
    except Exception as exc:  # noqa: BLE001
        removed.append(f"store_error:{type(exc).__name__}")
    uid = uuid_module.UUID(user_id)
    async with session_factory() as session:
        events = (await session.scalars(
            select(MemoryEvent).where(MemoryEvent.user_id.in_([uid])))).all()
        for row in events:
            await session.delete(row)
        jobs = (await session.scalars(
            select(MemoryExtractionJob).where(MemoryExtractionJob.user_id.in_([uid])))).all()
        for row in jobs:
            await session.delete(row)
        turns = (await session.scalars(
            select(Turn).where(Turn.user_id.in_([uid])))).all()
        for row in turns:
            await session.delete(row)
        threads = (await session.scalars(
            select(Thread).where(Thread.user_id.in_([uid])))).all()
        for row in threads:
            await session.delete(row)
        user_row = await session.get(User, uid)
        if user_row is not None:
            await session.delete(user_row)
        await session.commit()
    return removed


async def _run_scenario(scn: dict, session_factory, store) -> dict:
    """单场景：合成 user/thread/turns → create_manual_job → run_job → 读结果 → 清理。"""
    sid = scn["id"]
    user_id = str(uuid_module.uuid4())
    line: dict = {"scenario_id": sid}
    try:
        # ---- 种子数据（合成用户隔离）----
        async with session_factory() as session:
            session.add(User(id=uuid_module.UUID(user_id), name="mdq3-eval"))
            await session.flush()  # users 先落——无 relationship 的两 mapper 单次 flush
            # 会被 UOW 排序歧义翻转（threads 先发），逐表 flush 钉死顺序
            thread = Thread(user_id=uuid_module.UUID(user_id), title=f"mdq3-eval {sid}")
            session.add(thread)
            await session.flush()
            thread_id = str(thread.id)
            turn_ids: dict[str, str] = {}
            for t in scn.get("turns", []):
                row = Turn(
                    thread_id=thread.id,
                    user_id=uuid_module.UUID(user_id),
                    mode="fast",
                    query=str(t["query"]),
                    answer_md=str(t.get("answer_head", "")),
                    incognito=False,
                    chat_model_key="glm",
                    model_name="mdq3-eval",
                    created_at=_turn_created_at(t.get("days_ago", 0), t.get("task_seq", 1)),
                )
                session.add(row)
                await session.flush()
                turn_ids[t["turn_id"]] = str(row.id)
            svc_req = _CapturingService(session, store, session_factory=session_factory)
            job_id, _status = await svc_req.create_manual_job(user_id=user_id, thread_id=thread_id)
            await session.commit()
        line["input_turn_ids_map"] = turn_ids

        # ---- 真管线执行（worker 形，LLM 边界捕获）----
        svc = _CapturingService(None, store, session_factory=session_factory)
        await svc.run_job(job_id)

        # ---- 读取结果 ----
        async with session_factory() as session:
            job = await session.get(MemoryExtractionJob, uuid_module.UUID(job_id))
            line["job_status"] = job.status
            line["job_error"] = dict(job.error) if isinstance(job.error, dict) else None
            line["usage"] = dict(job.usage) if isinstance(job.usage, dict) else {}
            line["ops"] = [dict(x) for x in (job.applied or []) if isinstance(x, dict)]
        ns = ("users", user_id, "memories")
        items = await store.asearch(ns, limit=1000)
        line["written"] = [dict(item.value) for item in items]
        line["written_keys"] = [str(item.key) for item in items]

        # ---- raw_candidates = memory.extract 原始模型输出（门 ②~⑤ 之前）----
        extract_calls = [c for c in svc.llm_calls if c["run_name"] == "memory.extract"]
        consolidate_calls = [c for c in svc.llm_calls if c["run_name"] == "memory.consolidate"]
        line["llm_call_count"] = len(svc.llm_calls)
        if extract_calls:
            # extract 原始 content 留痕（基线审计面；截断 800 字符）
            line["extract_content_head"] = str(extract_calls[0]["content"])[:800]
            try:
                parsed = _parse_llm_json(extract_calls[0]["content"])
                cands = parsed.get("candidates") if isinstance(parsed, dict) else None
                line["raw_candidates"] = cands if isinstance(cands, list) else []
                if not isinstance(cands, list):
                    line["raw_parse_note"] = "extract 输出无 candidates 数组"
            except Exception as exc:  # noqa: BLE001 —— 解析失败如实记录（job 会 failed）
                line["raw_candidates"] = []
                line["raw_parse_error"] = f"{type(exc).__name__}: {exc}"[:200]
        else:
            line["raw_candidates"] = []
            line["raw_parse_note"] = "extract 调用未发生（job 失败于更早步骤）"
        if consolidate_calls:
            line["consolidate_content_head"] = consolidate_calls[0]["content"][:400]
    except Exception as exc:  # noqa: BLE001 —— 单场景失败如实记录，不中断批次
        import traceback as _tb
        line["runner_error"] = f"{type(exc).__name__}: {exc}"[:200]
        line["runner_error_tb"] = _tb.format_exc()[-800:]
        line.setdefault("raw_candidates", [])
        line.setdefault("written", [])
        line.setdefault("ops", [])
        line.setdefault("job_status", "runner_error")
    finally:
        try:
            line["cleanup"] = await _cleanup(session_factory, store, user_id)
        except Exception as exc:  # noqa: BLE001
            line["cleanup"] = [f"cleanup_error:{type(exc).__name__}"]
    return line


async def main_async(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="MDQ-3 批评比 runner（真 run_job）")
    parser.add_argument("--golden", type=pathlib.Path, default=DEFAULT_GOLDEN)
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--scenario", type=str, default=None, help="逗号分隔场景 id 过滤")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--no-asset-center", action="store_true",
                        help="跳过 Nacos 资产中心（用内置默认提示词/映射）")
    args = parser.parse_args(argv)

    golden = json.loads(args.golden.read_text(encoding="utf-8"))
    scenarios = golden["scenarios"]
    if args.scenario:
        want = {s.strip() for s in args.scenario.split(",") if s.strip()}
        scenarios = [s for s in scenarios if s["id"] in want]
    if args.limit:
        scenarios = scenarios[: args.limit]

    meta: dict = {"asset_center": "builtin_fallback", "scenarios": len(scenarios)}
    if not args.no_asset_center:
        try:
            await start_asset_center()
            meta["asset_center"] = "nacos"
        except Exception as exc:  # noqa: BLE001 —— 回落内置默认（resolve_prompt 契约形态）
            meta["asset_center_error"] = f"{type(exc).__name__}: {exc}"[:200]

    runtime = get_memory_store_runtime()
    await runtime.start()
    store = runtime.store
    session_factory = get_session_factory()
    started = _dt.datetime.now()
    print(f"[mdq3-run] asset_center={meta['asset_center']} scenarios={len(scenarios)} "
          f"start={started.isoformat(timespec='seconds')}", flush=True)

    counts: dict[str, int] = {}
    with args.out.open("w", encoding="utf-8") as fh:
        for idx, scn in enumerate(scenarios, 1):
            t0 = _dt.datetime.now()
            line = await _run_scenario(scn, session_factory, store)
            line["duration_s"] = round((_dt.datetime.now() - t0).total_seconds(), 2)
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
            fh.flush()
            status = str(line.get("job_status"))
            counts[status] = counts.get(status, 0) + 1
            n_raw = len(line.get("raw_candidates") or [])
            n_written = len(line.get("written") or [])
            print(f"[mdq3-run {idx}/{len(scenarios)}] {scn['id']} status={status} "
                  f"raw={n_raw} written={n_written} {line['duration_s']}s", flush=True)

    await runtime.stop()
    finished = _dt.datetime.now()
    print(f"[mdq3-run] done in {(finished - started).total_seconds():.0f}s "
          f"job_status={counts} -> {args.out}", flush=True)
    meta_summary = {"meta": meta, "job_status_counts": counts,
                    "duration_s": round((finished - started).total_seconds(), 1)}
    args.out.with_suffix(".meta.json").write_text(
        json.dumps(meta_summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0


def _upgrade_test_db() -> None:
    """测试库迁移推进到链头（仅测试库——同名守卫已在上游拦截；alembic 先于事件
    循环同步执行，env.py 自持 async 引擎；开发库不动——链头 0021 归用户自管）。"""
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "apps" / "search-api" / "alembic.ini"))
    command.upgrade(cfg, "head")


def main() -> int:
    _upgrade_test_db()
    return asyncio.run(main_async(sys.argv[1:]))


if __name__ == "__main__":
    sys.exit(main())

