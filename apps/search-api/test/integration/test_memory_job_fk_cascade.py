"""integration 层：删除线程级联清 memory_extraction_jobs（缺陷回归，迁移 0024；
requires_db；跑在 .env.test 测试库）。

缺陷背景（2026-12-09）：M6 记忆抽取管道上线后线程会落 memory_extraction_jobs 行，
而该表 thread_id FK 在 0019 建表时未带级联策略（裸 FK）。`ThreadService.delete_thread`
的显式级联链只删 turns → threads，删 threads 时撞

    ForeignKeyViolationError: update or delete on table "threads" violates foreign key
    constraint "memory_extraction_jobs_thread_id_fkey" on table "memory_extraction_jobs"

REST 面表现为侧边栏删除线程 500。修复=迁移 0024 重建 FK 为 ON DELETE CASCADE（job 行
是纯线程从属物，与其他从属表 CASCADE 口径一致），ORM 同步。

本用例锁行为而非 DDL：真库造 用户+线程+job 行 → ThreadService.delete_thread →
断言成功、thread/job 行均消失，且**他线程的 job 行不受影响**（级联范围不越界）。
unit 层无法复现（级联是 DB 行为），故落 integration。

**接受窗口裁决（2026-12-09，用户裁决=接受窗口+契约注记，非缺陷修复面）**：删线程会
级联终止该线程 running/pending 的抽取任务（worker 读到 row 为 None 静默收尾=任务放弃；
已写 store 记忆保留），审计/usage 可能缺账（memory-data-model.md §4.2 v1.9 为权威口径）。
本文件第二条用例（running 态 job）锁定该**已裁决行为契约**——它在修复落地后即为绿，
不是缺陷回归用例（红→绿只属第一条 FK 500 回归）。
"""
import uuid

import pytest
from sqlalchemy import select

from app.core.config import common_settings
from app.db.models import MemoryExtractionJob, Thread
from app.db.session import get_session_factory
from app.services.thread_service import ThreadService

pytestmark = pytest.mark.requires_db


class _NoopPurger:
    """对象清理假体（同 test_thread_service._FakePurger 签名）：本用例只锁 DB 级联，
    MinIO/沙箱目录面零物理调用。"""

    async def purge_thread_objects(self, *, user_id: str, thread_id: str) -> None:
        return None

    async def purge_turn_images(self, *, user_id: str, turn_ids: list[str]) -> None:
        return None

    async def purge_sandbox_artifacts(self, *, thread_id: str) -> None:
        return None


async def test_delete_thread_cascades_memory_extraction_jobs(migrated_db) -> None:
    """删线程成功且该线程 job 行随 FK CASCADE 清除；他线程 job 行保留。"""
    user_id = uuid.UUID(common_settings.default_user_id)
    factory = get_session_factory()

    # 造两线程各一条 job（active 部分唯一索引按 thread 维度，互不冲突）
    async with factory() as session:
        thread = Thread(user_id=user_id, title="待删线程：记忆抽取任务行")
        other = Thread(user_id=user_id, title="保留线程：job 级联范围外")
        session.add_all([thread, other])
        await session.flush()
        job = MemoryExtractionJob(
            user_id=user_id, thread_id=thread.id, trigger_type="manual"
        )
        other_job = MemoryExtractionJob(
            user_id=user_id, thread_id=other.id, trigger_type="manual"
        )
        session.add_all([job, other_job])
        await session.commit()
        thread_id, other_id, job_id, other_job_id = (
            thread.id,
            other.id,
            job.id,
            other_job.id,
        )

    # 真路径：service 显式删 turns → threads（无 turns 时直删 threads，撞 FK 的正是此处）
    async with factory() as session:
        service = ThreadService(session, object_purger=_NoopPurger())
        result = await service.delete_thread(str(thread_id), user_id=str(user_id))
        await session.commit()
    assert result.deleted is True

    async with factory() as session:
        assert await session.get(Thread, thread_id) is None
        assert await session.get(MemoryExtractionJob, job_id) is None
        # 级联范围不越界：他线程线程行与 job 行原样保留
        assert await session.get(Thread, other_id) is not None
        assert await session.get(MemoryExtractionJob, other_job_id) is not None
        remaining = (
            await session.scalars(
                select(MemoryExtractionJob).where(
                    MemoryExtractionJob.thread_id == thread_id
                )
            )
        ).all()
        assert remaining == []


async def test_delete_thread_cascades_running_memory_job_accepted_window(
    migrated_db,
) -> None:
    """接受窗口契约（2026-12-09 用户裁决）：running 态 job 不阻断删线程，级联清除。

    行为契约：delete_thread 的 in-flight 判定只看 turns（api.md §2.11），抽取 job 的
    running/pending 态**不**触发 409005；job 行随 FK CASCADE 消失 → 该抽取任务被级联
    终止（worker 后续 session.get 得 None 静默收尾=任务放弃；已写 store 记忆保留）。
    本用例锁「删除成功 + job 行消失」这一已裁决结果，不回指缺陷（数据后果窗口见
    memory-data-model.md §4.2 v1.9 注）。
    """
    user_id = uuid.UUID(common_settings.default_user_id)
    factory = get_session_factory()

    async with factory() as session:
        thread = Thread(user_id=user_id, title="待删线程：running 抽取任务")
        session.add(thread)
        await session.flush()
        job = MemoryExtractionJob(
            id=uuid.uuid4(),
            user_id=user_id,
            thread_id=thread.id,
            trigger_type="manual",
            status="running",
        )
        session.add(job)
        await session.commit()
        thread_id, job_id = thread.id, job.id

    # running job 不构成删除阻塞（in-flight 判定只看 turns）——删除成功
    async with factory() as session:
        service = ThreadService(session, object_purger=_NoopPurger())
        result = await service.delete_thread(str(thread_id), user_id=str(user_id))
        await session.commit()
    assert result.deleted is True

    async with factory() as session:
        assert await session.get(Thread, thread_id) is None
        # 接受窗口行为：job 行被级联清除（worker 后续读 row 为 None → 静默任务放弃）
        assert await session.get(MemoryExtractionJob, job_id) is None
