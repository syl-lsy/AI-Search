"""integration：KB 图片管线（REQ-072/A58，KB 图片管线批 2——真依赖，读 .env.test/.env）。

覆盖面（方案 §7.1 integration 行）：
1. 迁移 0023_kb_images 三段真库（建表/五索引/两 FK/零 CHECK → downgrade → 再 upgrade
   + alembic check 零漂移）；
2. 真 MinIO 流式上传/回读字节一致 + sha256（`put_kb_object_stream` /
   `open_kb_object_stream`）；
3. 真 PGL 行锁状态机端到端：pending→lease→fetched→content→stored→代理读回；
4. 真 PGL 并发（两请求同票据仅一成功——`SELECT … FOR UPDATE` + CAS）；
5. 真沙箱出网探针：放行恰两个 host 名（中继源 + 飞书下载域），其他名字面被拒；
   容器残留为零（destroy finally）。

缺凭证/不可达按需 skip（sandbox/MinIO/DB 各自挂牌，不让命令红掉）。
"""

import asyncio
import hashlib
import subprocess
import uuid
from pathlib import Path

import pytest
from dotenv import dotenv_values
from sqlalchemy import select

from app.db.models.kb import KbDocument
from app.db.models.kb_image import KbImage
from app.rag.kb_image_ticket import hash_ticket, new_ticket
from app.rag.storage import (
    close_kb_object_stream,
    get_kb_minio_client,
    iter_kb_object_stream,
    open_kb_object_stream,
    put_kb_object_stream,
)
from app.services.kb_image_service import KbImageService

REPO_ROOT = Path(__file__).resolve().parents[4]
_USER = "00000000-0000-4000-8000-000000000001"  # .env DEFAULT_USER_ID（迁移 seed）
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"kb-image-pipeline-payload" * 100


# ---------------------------------------------------------------------------
# 1. 迁移 0023_kb_images（三段真库）
# ---------------------------------------------------------------------------


def _connect(info):
    import psycopg2

    return psycopg2.connect(
        host=info.host,
        port=int(info.port),
        user=info.user,
        password=info.password,
        dbname=info.name,
        connect_timeout=5,
    )


def _table_columns(cursor, table: str) -> list[tuple]:
    cursor.execute(
        "SELECT column_name, data_type, character_maximum_length, is_nullable "
        "FROM information_schema.columns WHERE table_schema='public' AND table_name=%s "
        "ORDER BY ordinal_position",
        (table,),
    )
    return cursor.fetchall()


def _index_names(cursor, table: str) -> set[str]:
    cursor.execute(
        "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename=%s",
        (table,),
    )
    return {row[0] for row in cursor.fetchall()}


def test_0023_kb_images_upgrade_downgrade_upgrade(alembic, test_db, db_truncate) -> None:
    """0023（data-model §1.23 v1.34）三段真库验证。"""
    alembic(["upgrade", "head"])
    alembic(["downgrade", "0022"])

    alembic(["upgrade", "0023"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0023",)]
        columns = _table_columns(cursor, "kb_images")
        names = [c[0] for c in columns]
        assert names == [
            "id",
            "user_id",
            "doc_id",
            "node_id",
            "parent_node_id",
            "block_id",
            "image_token",
            "object_key",
            "original_object_key",
            "ext",
            "content_type",
            "width",
            "height",
            "size_bytes",
            "sha256",
            "status",
            "fail_reason",
            "text_status",
            "text_source",
            "ocr_text",
            "caption",
            "chunk_id",
            "ticket_hash",
            "ticket_expires_at",
            "created_at",
            "updated_at",
        ]
        assert _index_names(cursor, "kb_images") == {
            "kb_images_pkey",
            "uq_kb_images_doc_node",
            "uq_kb_images_ticket_hash",
            "idx_kb_images_user_doc",
            "idx_kb_images_chunk",
            "idx_kb_images_doc_parent",
        }
        # 部分唯一索引判据（WHERE ticket_hash IS NOT NULL）
        cursor.execute(
            "SELECT indexdef FROM pg_indexes WHERE indexname='uq_kb_images_ticket_hash'"
        )
        indexdef = cursor.fetchone()[0]
        assert "UNIQUE" in indexdef.upper() and "ticket_hash IS NOT NULL" in indexdef
        # 两 FK：doc_id CASCADE、chunk_id SET NULL
        cursor.execute(
            "SELECT confdeltype FROM pg_constraint WHERE conrelid='kb_images'::regclass "
            "AND contype='f' ORDER BY contype"
        )
        assert sorted(row[0] for row in cursor.fetchall()) == ["c", "n"]
        # 零 CHECK（§4 规则：值域由应用层校验承担）
        cursor.execute(
            "SELECT conname FROM pg_constraint WHERE conrelid='kb_images'::regclass "
            "AND contype='c'"
        )
        assert cursor.fetchall() == []

    alembic(["downgrade", "0022"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0022",)]
        cursor.execute("SELECT to_regclass('public.kb_images')")
        assert cursor.fetchone()[0] is None

    alembic(["upgrade", "head"])
    alembic(["check"])  # ORM metadata 对齐零漂移


# ---------------------------------------------------------------------------
# 2. 真 MinIO 流式通道
# ---------------------------------------------------------------------------


def _minio_or_skip():
    try:
        client = get_kb_minio_client()
        client.bucket_exists("ai-search-kb")
        return client
    except Exception as exc:  # noqa: BLE001 —— 不可达即 skip（挂牌）
        pytest.skip(f"MinIO 不可达（{type(exc).__name__}）——真存储面 skip")


async def test_minio_stream_put_and_read_bytes_identical() -> None:
    client = _minio_or_skip()
    user_id, doc_id = str(uuid.uuid4()), str(uuid.uuid4())
    key = f"kb/{user_id}/{doc_id}/img/stream1.png"

    async def _produce():
        for start in range(0, len(PNG_BYTES), 37):
            yield PNG_BYTES[start : start + 37]

    total, digest = await put_kb_object_stream(
        key, _produce(), length=len(PNG_BYTES), content_type="image/png", client=client
    )
    assert total == len(PNG_BYTES)
    assert digest == hashlib.sha256(PNG_BYTES).hexdigest()

    response = await open_kb_object_stream(key, client=client)
    received = b"".join([chunk async for chunk in iter_kb_object_stream(response)])
    await asyncio.to_thread(close_kb_object_stream, response)
    assert received == PNG_BYTES  # 字节一致

    await asyncio.to_thread(client.remove_object, "ai-search-kb", key)


async def test_put_stream_length_mismatch_raises() -> None:
    client = _minio_or_skip()
    user_id, doc_id = str(uuid.uuid4()), str(uuid.uuid4())
    key = f"kb/{user_id}/{doc_id}/img/short.png"

    async def _short():
        yield PNG_BYTES[:16]

    from app.rag.storage import IrStorageError

    with pytest.raises(IrStorageError):
        await put_kb_object_stream(
            key, _short(), length=len(PNG_BYTES), content_type="image/png", client=client
        )


# ---------------------------------------------------------------------------
# 3/4. 真 PGL 状态机 + 行锁并发
# ---------------------------------------------------------------------------


async def _create_doc_and_row(*, status: str = "pending") -> tuple[str, str]:
    """建 kb_documents + kb_images 行（真库；返回 (doc_id, ticket 明文)）。"""
    from app.db.session import get_session_factory

    ticket, digest = new_ticket()
    doc_id = uuid.uuid4()
    row_id = uuid.uuid4()
    async with get_session_factory()() as session:
        session.add(
            KbDocument(
                id=doc_id,
                user_id=uuid.UUID(_USER),
                doc_type="docx",
                title="图片管线集成夹具",
                status="ready",
                parse_meta={"feishu": {"space_id": "sp1", "node_token": "n1"}},
            )
        )
        session.add(
            KbImage(
                id=row_id,
                user_id=uuid.UUID(_USER),
                doc_id=doc_id,
                node_id=f"fs:blk:{row_id.hex[:12]}",
                block_id=row_id.hex[:12],
                image_token="tok-int",
                status=status,
                ticket_hash=digest,
                ticket_expires_at=_future(),
            )
        )
        await session.commit()
    return str(doc_id), ticket


def _future():
    from datetime import UTC, datetime, timedelta

    return datetime.now(UTC) + timedelta(seconds=300)


async def test_state_machine_end_to_end_with_real_minio(db_truncate) -> None:
    """pending→lease→fetched→content→stored→代理读回（真 PGL + 真 MinIO）。"""
    client = _minio_or_skip()
    _doc_id, ticket = await _create_doc_and_row()

    async def _provider(_token: str) -> str:
        return "https://internal-api-drive-stream.feishu.cn/file/int"

    from app.rag.storage import put_kb_object_stream as real_put

    class _RealStorage:
        async def put_stream(self, key, chunks, *, length, content_type):
            return await real_put(key, chunks, length=length, content_type=content_type, client=client)

        async def open_stream(self, key):
            return await open_kb_object_stream(key, client=client)

    from app.db.session import get_session_factory

    row = None
    try:
        async with get_session_factory()() as session:
            service = KbImageService(session, url_provider=_provider, storage=_RealStorage())
            assert await service.lease(ticket) is not None
            assert await service.lease(ticket) is None  # 重放（已 fetched）

        async def _chunks():
            yield PNG_BYTES

        async with get_session_factory()() as session:
            service = KbImageService(session, storage=_RealStorage())
            assert await service.store_content(ticket, _chunks(), content_length=len(PNG_BYTES))
            assert await service.store_content(ticket, _chunks(), content_length=len(PNG_BYTES)) is False

        async with get_session_factory()() as session:
            row = await session.scalar(select(KbImage).where(KbImage.ticket_hash == hash_ticket(ticket)))
            assert row is None  # 终态票据置 null（查询不到）
            row = await session.scalar(select(KbImage))
            assert row.status == "stored"
            assert row.sha256 == hashlib.sha256(PNG_BYTES).hexdigest()
            assert row.size_bytes == len(PNG_BYTES)
            assert row.object_key == f"kb/{_USER}/{row.doc_id}/img/{row.block_id}.png"

        async with get_session_factory()() as session:
            service = KbImageService(session, storage=_RealStorage())
            image = await service.open_image(str(row.id), user_id=_USER)
            body = b"".join([chunk async for chunk in image.stream()])
            assert body == PNG_BYTES
            assert image.etag == hashlib.sha256(PNG_BYTES).hexdigest()
    finally:
        if row is not None and row.object_key:
            await asyncio.to_thread(client.remove_object, "ai-search-kb", row.object_key)


async def test_row_lock_two_concurrent_uploads_only_one_wins(db_truncate) -> None:
    """并发同票据：行锁 + CAS —— 恰一个成功（第二请求锁等待后读到 stored → 拒绝）。"""
    _doc_id, ticket = await _create_doc_and_row(status="fetched")
    from app.db.session import get_session_factory

    class _SlowStorage:
        async def put_stream(self, key, chunks, *, length, content_type):
            total = 0
            digest = hashlib.sha256()
            async for chunk in chunks:
                total += len(chunk)
                digest.update(chunk)
            await asyncio.sleep(0.3)  # 持锁窗（模拟真实流式上传耗时）
            return total, digest.hexdigest()

    async def _attempt() -> bool:
        async def _chunks():
            yield PNG_BYTES

        async with get_session_factory()() as session:
            service = KbImageService(session, storage=_SlowStorage())
            return await service.store_content(ticket, _chunks(), content_length=len(PNG_BYTES))

    results = await asyncio.gather(_attempt(), _attempt())
    assert sorted(results) == [False, True]  # 恰一成功


# ---------------------------------------------------------------------------
# 5. 真沙箱出网探针（放行恰两 host 名）
# ---------------------------------------------------------------------------

_CRED_KEYS = ("OPEN_SANDBOX_API_KEY", "SANDBOX_API_BASE_URL", "SANDBOX_IMAGE")


def _sandbox_creds() -> dict[str, str]:
    values: dict[str, str] = {}
    for env_file in (REPO_ROOT / ".env.test", REPO_ROOT / ".env"):
        if env_file.exists():
            for key, value in dotenv_values(env_file).items():
                if key in _CRED_KEYS and value:
                    values.setdefault(key, value)
    key = values.get("OPEN_SANDBOX_API_KEY", "")
    if not key or key.startswith("<"):
        pytest.skip("OPEN_SANDBOX_API_KEY 未就位——真沙箱探针 skip")
    values.setdefault("SANDBOX_API_BASE_URL", "http://127.0.0.1:8801")
    values.setdefault("SANDBOX_IMAGE", "opensandbox-python-node:1.0")
    return values


def _container_count() -> int:
    out = subprocess.run(
        ["docker", "ps", "-a", "--format", "{{.ID}}"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return len([line for line in out.stdout.splitlines() if line.strip()])


def _domain_of(base_url: str) -> str:
    from urllib.parse import urlsplit

    return urlsplit(base_url).netloc or base_url


async def test_real_sandbox_egress_allows_exactly_two_hosts() -> None:
    """放行对端可达 + 名称面其余拒（F4 回归 + R50 实态：两 host 名、无端口粒度）。"""
    from app.rag import image_sandbox as mod

    creds = _sandbox_creds()
    try:
        import opensandbox  # noqa: F401
    except ImportError:
        pytest.skip("opensandbox SDK 未安装——真沙箱探针 skip")

    sdk = mod._load_sdk()
    relay_origin = "http://host.docker.internal:8300"
    policy = mod.build_network_policy(sdk, relay_origin)
    before = _container_count()
    sandbox = None
    try:
        sandbox = await mod._create_sandbox(
            api_key=creds["OPEN_SANDBOX_API_KEY"],
            domain=_domain_of(creds["SANDBOX_API_BASE_URL"]),
            image=creds["SANDBOX_IMAGE"],
            lifetime_s=120,
            ready_timeout_s=60,
            network_policy=policy,
        )
        script = (
            "import json,socket,urllib.request\n"
            "out={}\n"
            "for name in ['host.docker.internal','internal-api-drive-stream.feishu.cn','example.com']:\n"
            "    try:\n"
            "        socket.gethostbyname(name); out[name]='resolved'\n"
            "    except Exception as exc:\n"
            "        out[name]=type(exc).__name__\n"
            "try:\n"
            "    urllib.request.urlopen('https://internal-api-drive-stream.feishu.cn/', timeout=10)\n"
            "    out['feishu_http']='ok'\n"
            "except Exception as exc:\n"
            "    out['feishu_http']=type(exc).__name__\n"
            "print(json.dumps(out))\n"
        )
        path = "/root/workspace/_kb_image_egress_probe.py"
        await mod._write_file(sandbox, path, script)
        execution = await mod._run_command(
            sandbox, f"python3 {path}", timeout_s=60, workdir="/root/workspace"
        )
        import json

        result = json.loads(str(execution.text).strip().splitlines()[-1])
        assert result["host.docker.internal"] == "resolved"  # 中继源放行
        assert result["internal-api-drive-stream.feishu.cn"] == "resolved"  # 飞书域放行
        assert result["example.com"] != "resolved"  # 名称面其余拒
        # 飞书域 HTTP 可达（404 亦为可达；URLError 才算不可达）
        assert result["feishu_http"] != "URLError"
    finally:
        if sandbox is not None:
            sandbox_id = str(getattr(sandbox, "id", "") or "")
            await mod._destroy(sandbox)
            if sandbox_id:
                listing = subprocess.run(
                    ["docker", "ps", "-a", "--filter", f"id={sandbox_id}", "--format", "{{.ID}}"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                assert listing.stdout.strip() == ""  # destroy finally → 本沙箱零残留
        _ = before


# ---------------------------------------------------------------------------
# 6. 回填编排 × 真库仓储（KbImageRowStore 三方法 + 假沙箱）
# ---------------------------------------------------------------------------


async def test_row_store_prepare_finalize_and_fail(db_truncate) -> None:
    """KbImageRowStore：建/重置 pending（UNIQUE 幂等）→ finalize 宽高 → 失败终态。"""
    from datetime import UTC, datetime, timedelta

    from app.rag.image_backfill import KbImageRowStore
    from app.rag.kb_image_ticket import hash_ticket, new_ticket

    doc_id, _ticket = await _create_doc_and_row()
    store = KbImageRowStore()
    ticket, digest = new_ticket()
    kwargs = dict(
        doc_id=doc_id,
        node_id="fs:blk:imgA",
        user_id=_USER,
        parent_node_id="fs:blk:p1",
        block_id="imgA",
        image_token="tokA",
        ticket_hash=digest,
        expires_at=datetime.now(UTC) + timedelta(seconds=300),
    )
    row_id = await store.prepare(**kwargs)
    row_id2 = await store.prepare(**dict(kwargs, ticket_hash=hash_ticket("x")))  # 同键重置
    assert row_id == row_id2

    from app.db.session import get_session_factory
    from app.db.models.kb_image import KbImage

    async with get_session_factory()() as session:
        row = await session.get(KbImage, uuid.UUID(row_id))
        assert row.status == "pending" and row.ticket_hash == hash_ticket("x")

        # 模拟中继 PUT 完成（真实链路里由 /content 端点写）
        row.status = "stored"
        row.object_key = f"kb/{_USER}/{doc_id}/img/imgA.png"
        row.ext = "png"
        row.content_type = "image/png"
        row.sha256 = "b" * 64
        row.ticket_hash = None
        await session.commit()

    projection = await store.finalize_dimensions(row_id, width=640, height=480)
    assert projection is not None and projection["width"] == 640

    async with get_session_factory()() as session:
        row = await session.get(KbImage, uuid.UUID(row_id))
        assert row.width == 640 and row.height == 480

    # P1-2/P2-1：stored 行拒绝被迟到的 mark_failed 覆盖（行锁 CAS 守卫）
    await store.mark_failed(row_id, "store_failed")
    async with get_session_factory()() as session:
        row = await session.get(KbImage, uuid.UUID(row_id))
        assert row.status == "stored"  # 守卫：已成功落桶行不被误标失败
        assert row.fail_reason is None
        assert row.ticket_hash is None

    # pending 行仍可正常收口为 failed（失败终态可达）
    ticket2, digest2 = new_ticket()
    row2 = await store.prepare(
        **dict(kwargs, node_id="fs:blk:imgB", ticket_hash=digest2)
    )
    await store.mark_failed(row2, "store_failed")
    async with get_session_factory()() as session:
        row = await session.get(KbImage, uuid.UUID(row2))
        assert row.status == "failed" and row.fail_reason == "store_failed"
        assert row.ticket_hash is None


async def test_backfill_image_placeholders_with_real_store_and_fake_sandbox(
    db_truncate,
) -> None:
    """编排 × 真仓储：建行 → 假沙箱清单 ok（模拟中继已 stored）→ IR meta 回填。"""
    from app.db.models.kb_image import KbImage
    from app.db.session import get_session_factory
    from app.rag.image_backfill import backfill_image_placeholders
    from app.rag.image_sandbox import ImageJobOutcome, ImageJobResult
    from app.rag.ir_schema import IrNode

    doc_id, _ticket = await _create_doc_and_row()
    node = IrNode(
        id="fs:blk:imgB",
        parent_id="fs:blk:p1",
        type="image",
        meta={"raw_type": "feishu.image", "placeholder": True, "image_token": "tokB"},
    )
    root = IrNode(
        id="fs:node:t1",
        parent_id=None,
        type="document",
        title="文档",
        meta={"raw_type": "feishu.page"},
        children=[node],
    )

    class _FakeSandbox:
        async def run_job(self, items, *, relay_origin, max_image_mb, long_edge_max=2048):
            # 模拟中继 /content 已完成：把行置 stored（真实链路由 PUT 端点承担）
            async with get_session_factory()() as session:
                row = await session.scalar(
                    select(KbImage).where(KbImage.node_id == "fs:blk:imgB")
                )
                row.status = "stored"
                row.object_key = f"kb/{_USER}/{doc_id}/img/imgB.png"
                row.ext = "png"
                row.content_type = "image/png"
                row.sha256 = "c" * 64
                await session.commit()
            return ImageJobResult(
                ok=True,
                outcomes=(
                    ImageJobOutcome(
                        node_id="fs:blk:imgB",
                        ok=True,
                        size_bytes=10,
                        width=320,
                        height=200,
                        sha256="c" * 64,
                        ext="png",
                        content_type="image/png",
                    ),
                ),
            )

    report = await backfill_image_placeholders(
        root,
        doc_id=doc_id,
        user_id=_USER,
        spec={
            "kb": {
                "image": {
                    "enabled": True,
                    "max_images_per_doc": 200,
                    "max_image_mb": 10,
                    "sandbox_timeout_s": 120,
                }
            }
        },
        sandbox_client=_FakeSandbox(),
        sandbox_enabled=True,
        relay_origin="http://host.docker.internal:8300",
    )

    assert report.stored == 1 and report.failed == {}
    assert node.meta["placeholder"] is False
    assert node.meta["minio_key"].endswith("/img/imgB.png")
    assert node.meta["width"] == 320 and node.meta["height"] == 200

    async with get_session_factory()() as session:
        row = await session.scalar(
            select(KbImage).where(KbImage.node_id == "fs:blk:imgB")
        )
        assert row.status == "stored" and row.width == 320
