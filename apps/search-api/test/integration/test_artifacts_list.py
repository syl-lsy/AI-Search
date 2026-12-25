"""integration 层：产物列表端点 api.md §5.2（M4 批次 1 段 3——REQ-024 真库真 HTTP）。

用例形态（真库 requires_db；沿 test_export_chain.py 行播种直驱范式——端点读表状态面，
播种等价且确定性）：
- **200 混合列表**：export 真链产 report 行 + ORM 播种 code_output 行（显式 created_at
  控序）→ GET 列表两类同列、created_at DESC、§5.2 八键逐键、信封 code=0；
- **空列表**：零产物线程 → total=0/items=[]（前端不渲染区块语义）；
- **404001 越权/不存在同码**：他人线程与未知 uuid 同码不泄漏存在性；
- **download_path 回归**：列表条目 download_path 原样请求 → 200 FileResponse
  （code_output 物理文件——is_stream 逃逸面沿 §5.3 既有形态）；
- **has_artifacts 仅 code_output 投影**：零 report 行、仅 code_output 行 → thread
  详情 has_artifacts=true（EXISTS 投影对 code_output 同样成立——thread_service.py:282）。
"""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.core.config import common_settings, sandbox_settings

pytestmark = pytest.mark.requires_db

_ANSWER = "# 调研报告\n\n## 摘要\n\n核心发现。\n"


@pytest.fixture(autouse=True)
def _isolate_artifacts_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "sandbox"
    monkeypatch.setattr(sandbox_settings, "artifacts_dir", str(target))
    return target


def _user_uuid() -> uuid.UUID:
    return uuid.UUID(common_settings.default_user_id)


async def _seed_thread() -> str:
    from app.db.models.thread import Thread
    from app.db.session import get_session_factory

    thread_uuid = uuid.uuid4()
    factory = get_session_factory()
    async with factory() as session:
        session.add(Thread(id=thread_uuid, user_id=_user_uuid(), title="产物列表实测"))
        await session.commit()
    return str(thread_uuid)


async def _seed_turn(thread_id: str, *, answer_md: str | None = _ANSWER) -> str:
    from app.db.models.turn import Turn
    from app.db.session import get_session_factory

    turn_uuid = uuid.uuid4()
    factory = get_session_factory()
    async with factory() as session:
        session.add(
            Turn(
                id=turn_uuid,
                thread_id=uuid.UUID(thread_id),
                user_id=_user_uuid(),
                mode="deep",
                status="completed",
                query="产物列表实测",
                chat_model_key="qwen",
                model_name="seed",
                answer_md=answer_md,
                finished_at=datetime.now(UTC),
            )
        )
        await session.commit()
    return str(turn_uuid)


async def _seed_code_output(
    thread_id: str,
    turn_id: str,
    *,
    rel_path: str,
    filename: str = "artifacts/trend.png",
    minutes_later: int = 1,
) -> uuid.UUID:
    """播种 code_output 行（显式 created_at 控 DESC 序）+ 物理文件落隔离目录。"""
    from app.db.models.artifact import Artifact
    from app.db.session import get_session_factory

    row_id = uuid.uuid4()
    factory = get_session_factory()
    async with factory() as session:
        session.add(
            Artifact(
                id=row_id,
                user_id=_user_uuid(),
                thread_id=uuid.UUID(thread_id),
                turn_id=uuid.UUID(turn_id),
                artifact_type="code_output",
                filename=filename,
                rel_path=rel_path,
                size_bytes=13,
                content_type="image/png",
                created_at=datetime.now(UTC) + timedelta(minutes=minutes_later),
            )
        )
        await session.commit()
    target = Path(sandbox_settings.artifacts_dir) / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"PNGDATA-BYTES")
    return row_id


EXPECTED_ITEM_KEYS = {
    "artifact_id", "artifact_type", "filename", "size_bytes",
    "content_type", "turn_id", "created_at", "download_path",
}


@pytest.mark.asyncio
async def test_mixed_list_report_plus_code_output_desc_order(async_client, migrated_db) -> None:
    thread_id = await _seed_thread()
    turn_id = await _seed_turn(thread_id)
    export_data = (await async_client.post(f"/api/v1/turns/{turn_id}/export")).json()["data"]
    rel = f"threads/{thread_id}/artifacts/turn{turn_id[:8]}/trend.png"
    await _seed_code_output(thread_id, turn_id, rel_path=rel, minutes_later=1)

    resp = await async_client.get(f"/api/v1/threads/{thread_id}/artifacts")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == "0" and body["message"] == "ok"
    data = body["data"]
    assert data["total"] == 2
    assert len(data["items"]) == 2
    for item in data["items"]:
        assert set(item) == EXPECTED_ITEM_KEYS  # §5.2 冻结 schema 逐键（零多键零缺键）
        assert item["download_path"].startswith(f"/api/v1/threads/{thread_id}/artifacts/")
    assert data["items"][0]["artifact_type"] == "code_output"  # created_at DESC 新在前
    assert data["items"][1]["artifact_type"] == "report"
    assert data["items"][1]["filename"] == export_data["filename"]


@pytest.mark.asyncio
async def test_empty_list_returns_zero_items(async_client, migrated_db) -> None:
    thread_id = await _seed_thread()
    await _seed_turn(thread_id)
    resp = await async_client.get(f"/api/v1/threads/{thread_id}/artifacts")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data == {"total": 0, "items": []}


@pytest.mark.asyncio
async def test_forbidden_and_unknown_thread_same_404001(async_client, migrated_db) -> None:
    thread_id = await _seed_thread()
    # 他人线程：种第二用户行（FK 合法）后重写归属（越权构造）
    from app.db.models.thread import Thread
    from app.db.models.user import User
    from app.db.session import get_session_factory

    other_user = uuid.uuid4()
    factory = get_session_factory()
    async with factory() as session:
        session.add(User(id=other_user, name="越权构造用户"))
        await session.flush()
        row = await session.get(Thread, uuid.UUID(thread_id))
        assert row is not None
        row.user_id = other_user
        await session.commit()

    forbidden = await async_client.get(f"/api/v1/threads/{thread_id}/artifacts")
    assert forbidden.status_code == 404
    assert forbidden.json()["code"] == "404001"
    unknown = await async_client.get(f"/api/v1/threads/{uuid.uuid4()}/artifacts")
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "404001"  # 同码不泄漏存在性


@pytest.mark.asyncio
async def test_download_path_from_list_item_works(async_client, migrated_db) -> None:
    """列表条目 download_path 原样请求 → 200 FileResponse（既有 download 面回归——
    code_output 物理文件形态）。"""
    thread_id = await _seed_thread()
    turn_id = await _seed_turn(thread_id)
    rel = f"threads/{thread_id}/artifacts/turn{turn_id[:8]}/chart.png"
    await _seed_code_output(thread_id, turn_id, rel_path=rel, filename="artifacts/chart.png")

    data = (await async_client.get(f"/api/v1/threads/{thread_id}/artifacts")).json()["data"]
    download_path = data["items"][0]["download_path"]
    resp = await async_client.get(download_path)
    assert resp.status_code == 200
    assert resp.content == b"PNGDATA-BYTES"


async def test_download_response_carries_nosniff_header(async_client, migrated_db) -> None:
    """§5.3 v1.63 钉注（OQ-62，评审修复轮 P1-5）：三类产物同路由强制
    `X-Content-Type-Options: nosniff`（MIME 嗅探 belt——attachment 处置降低直渲染
    风险，nosniff 防浏览器嗅探改判；code_output 面 LLM 脚本可产任意扩展名产物，
    guess_content_type 可给 text/html|image/svg+xml——零成本契约强制头）。"""
    thread_id = await _seed_thread()
    turn_id = await _seed_turn(thread_id)
    rel = f"threads/{thread_id}/artifacts/turn{turn_id[:8]}/chart.png"
    await _seed_code_output(thread_id, turn_id, rel_path=rel, filename="artifacts/chart.png")

    data = (await async_client.get(f"/api/v1/threads/{thread_id}/artifacts")).json()["data"]
    resp = await async_client.get(data["items"][0]["download_path"])
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"


@pytest.mark.asyncio
async def test_has_artifacts_projection_with_code_output_only(async_client, migrated_db) -> None:
    """has_artifacts 仅 code_output 投影：零 report 行、仅 code_output 行 → thread
    详情 has_artifacts=true（EXISTS 投影类型无关——thread_service.py:282）。"""
    thread_id = await _seed_thread()
    turn_id = await _seed_turn(thread_id, answer_md=None)
    rel = f"threads/{thread_id}/artifacts/turn{turn_id[:8]}/solo.png"
    await _seed_code_output(thread_id, turn_id, rel_path=rel, filename="artifacts/solo.png")

    detail = (await async_client.get(f"/api/v1/threads/{thread_id}")).json()["data"]
    assert detail["has_artifacts"] is True
    data = (await async_client.get(f"/api/v1/threads/{thread_id}/artifacts")).json()["data"]
    assert data["total"] == 1 and data["items"][0]["artifact_type"] == "code_output"


@pytest.mark.asyncio
async def test_has_artifacts_false_without_rows(async_client, migrated_db) -> None:
    """对照面：零产物线程 has_artifacts=false（投影负例）。"""
    thread_id = await _seed_thread()
    await _seed_turn(thread_id, answer_md=None)
    detail = (await async_client.get(f"/api/v1/threads/{thread_id}")).json()["data"]
    assert detail["has_artifacts"] is False
