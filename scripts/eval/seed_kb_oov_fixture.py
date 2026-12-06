"""REQ-071 D 段：test 库夹具语料准备/回收（**仅 `*_test_db`**；独占窗内执行）。

用途：给 `run_kb_oov_probe.py --env .env.test` 一轮受控语料——夹具内容全部来自
`scripts/eval/probes/kb_oov.json` 的 `test_fixture`（语料定义与探针数据同源、入 git，
不入任何提示词），可重复执行、可 `--clean` 回收。

硬守卫（防误伤开发/生产库）：目标库名必须以 `_test_db` 结尾，否则直接退出 1；
写入只限本次夹具用户 + 标题前缀 `REQ-071 `（`--clean` 按同一谓词删除，kb_chunks
经 FK CASCADE 级联；另按 user_id 兜底清本夹具用户的残留 chunk）。

纪律：凭据只从 `--env` 文件读 DB_ 组并注入进程环境（同 integration conftest），
零打印；SQL 全参数绑定；advisor 提示本文件非只读，**只允许在 test 库独占窗运行**
（先 `pgrep -f pytest` 确认为空——另一会话可能在用同一测试库）。

用法（仓库根）::

    uv run --package search-api python scripts/eval/seed_kb_oov_fixture.py --clean
    uv run --package search-api python scripts/eval/seed_kb_oov_fixture.py --seed
    # ... 跑 run_kb_oov_probe.py --env .env.test ...
    uv run --package search-api python scripts/eval/seed_kb_oov_fixture.py --clean

退出码：0=完成；1=守卫拒绝/运行失败。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from loguru import logger

REPO = Path(__file__).resolve().parents[2]
DEFAULT_PROBE = REPO / "scripts" / "eval" / "probes" / "kb_oov.json"
TEST_DB_SUFFIX = "_test_db"


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def inject_db_env(values: dict[str, str], *, db_name: str = "") -> None:
    for key, value in values.items():
        if key.startswith("DB_") and value:
            os.environ[key] = value
    if db_name:
        os.environ["DB_NAME"] = db_name
    os.environ["LOG_LEVEL"] = "ERROR"


def _zero_vector() -> str:
    """vec(1024) 零向量文本形（本夹具只测字面腿，零向量不参与任何检索判定）。"""
    return "[" + ",".join("0" for _ in range(1024)) + "]"


async def _clean(user_id: uuid.UUID, title_prefix: str) -> int:
    from sqlalchemy import text as sql_text

    from app.db.session import get_session_factory

    async with get_session_factory()() as session:
        result = await session.execute(
            sql_text(
                "DELETE FROM kb_documents WHERE user_id = :uid AND title LIKE :prefix"
            ),
            {"uid": user_id, "prefix": f"{title_prefix}%"},
        )
        # 兜底：本夹具用户的残留 chunk（防历史半写）
        await session.execute(
            sql_text("DELETE FROM kb_chunks WHERE user_id = :uid"), {"uid": user_id}
        )
        await session.commit()
    return int(getattr(result, "rowcount", 0) or 0)


async def _seed(fixture: dict[str, Any]) -> dict[str, int]:
    from sqlalchemy import text as sql_text

    from app.db.session import get_session_factory

    user_id = uuid.UUID(str(fixture["user_id"]))  # asyncpg uuid 编码面：对象入参最稳
    docs = fixture["documents"]
    inserted_docs = inserted_chunks = 0
    async with get_session_factory()() as session:
        for doc in docs:
            doc_id = uuid.uuid4()
            chunks = [str(c) for c in doc["chunks"]]
            await session.execute(
                sql_text(
                    "INSERT INTO kb_documents (id, user_id, doc_type, title, status,"
                    " chunk_count, parse_meta) VALUES (:id, :uid, :dtype, :title, :st,"
                    " :cnt, CAST(:meta AS jsonb))"
                ),
                {
                    "id": doc_id,
                    "uid": user_id,
                    "dtype": str(doc.get("doc_type") or "txt"),
                    "title": str(doc["title"]),
                    "st": "ready",
                    "cnt": len(chunks),
                    "meta": json.dumps({"fixture": "req071-kb_oov"}),
                },
            )
            inserted_docs += 1
            for index, content in enumerate(chunks):
                await session.execute(
                    sql_text(
                        "INSERT INTO kb_chunks (id, kb_doc_id, user_id, chunk_index,"
                        " content, token_count, embedding, meta)"
                        " VALUES (:id, :doc, :uid, :idx, :content, :tokens,"
                        " CAST(:vec AS vector), CAST(:meta AS jsonb))"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "doc": doc_id,
                        "uid": user_id,
                        "idx": index,
                        "content": content,
                        "tokens": max(1, len(content) // 2),
                        "vec": _zero_vector(),
                        "meta": json.dumps({"heading_path": [str(doc["title"])]}),
                    },
                )
                inserted_chunks += 1
        await session.commit()
    return {"documents": inserted_docs, "chunks": inserted_chunks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="REQ-071 D 段 test 库夹具语料（仅 *_test_db；--seed/--clean）"
    )
    parser.add_argument("--probe", default=str(DEFAULT_PROBE))
    parser.add_argument("--env", default=".env.test")
    parser.add_argument("--seed", action="store_true", help="写入夹具语料（先清同谓词残留）")
    parser.add_argument("--clean", action="store_true", help="按 user_id + 标题前缀回收")
    parser.add_argument(
        "--db-name", default="", help="覆盖 DB_NAME（隔离探针库：与 --env 同一实例、不同库名）"
    )
    args = parser.parse_args(argv)
    if not (args.seed or args.clean):
        parser.error("至少指定 --seed 或 --clean")

    env_path = Path(args.env) if Path(args.env).is_absolute() else REPO / args.env
    if not env_path.is_file():
        print(f"env 文件缺失：{env_path}", file=sys.stderr)
        return 1
    inject_db_env(load_env_file(env_path), db_name=args.db_name)
    logger.remove()

    from app.core.config import db_settings

    database = db_settings.name
    if not database.endswith(TEST_DB_SUFFIX):
        print(
            f"守卫拒绝：目标库 {database!r} 不是 {TEST_DB_SUFFIX} 结尾的测试库——"
            "本脚本只允许写 test 库",
            file=sys.stderr,
        )
        return 1

    probe = json.loads(Path(args.probe).read_text(encoding="utf-8"))
    fixture = probe["test_fixture"]
    user_id = uuid.UUID(str(fixture["user_id"]))
    prefix = str(fixture["title_prefix"])

    async def _run() -> None:
        try:
            if args.seed:
                removed = await _clean(user_id, prefix)
                counts = await _seed(fixture)
                print(
                    f"seed db={database} user={user_id} 清理旧行={removed}"
                    f" 新增 docs={counts['documents']} chunks={counts['chunks']}"
                )
            if args.clean:
                removed = await _clean(user_id, prefix)
                print(f"clean db={database} user={user_id} 删除 docs={removed}")
        finally:
            from app.db.session import get_engine

            try:
                await get_engine().dispose()
            except Exception:  # noqa: BLE001
                pass

    try:
        asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        print(f"夹具操作失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
