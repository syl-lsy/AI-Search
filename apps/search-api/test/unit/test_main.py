"""unit 层：main.py lifespan 收口（启动钩子孤儿轮清理 + KB 队列重入队 + 周期任务注册/优雅取消）。

覆盖点（data-model.md §4 启动钩子 / api.md §7.3 第 4 条 / ARCH §3.1 main.py 注）：
- 孤儿轮清理（启动钩子一次性）：running/queued → failed（error=进程重启语义），用
  turns ORM 实体级变更（select 表达式全参数绑定）；独立 AsyncSession 自管事务
  （lifespan 无请求级 get_db，短事务口径）；DB 路径走 mock session 假体——零网络零真实库；
- error 载荷契约形态：{code, message, stage_key}（data-model.md §1.3 turns.error），
  code 取错误码表兜底 500001（api.md §0 冻结表无「进程重启」专属码，不私增）；
- KB 队列重入队（M3/B16，seam——真队列消费归 B17/B20 worker）：两个只读计数查询
  （kb_documents 中间态 / kb_import_jobs pending+running）→ 返回行数由 lifespan
  登记；IN 列表常量与 data-model.md §4 逐字一致（漏改则重启静默卡死——契约注），
  单测锁死；只读零 commit（不造半成品 worker，无状态变更）；
- 失败语义：清理失败（DB 不可达）异常自钩子外抛、但 lifespan 捕获记日志不阻塞
  启动——恢复型 best-effort（幂等可重入，下次重启补做；就绪探针如实报 503）；
- 周期任务注册：CRON_TASKS 注册表 → 进程内 asyncio 周期任务，进入 lifespan 即注册
  且立即执行首轮（crons/__init__.py 调度口径：factory() → await → sleep 循环）；
- 任务异常不中断循环：记日志后进入下个周期重试（trace_cleanup 查询失败语义按此消费）；
- 停机优雅取消：yield 后逐个 cancel + gather(return_exceptions=True)——CancelledError
  送达任务、不外泄（crons/__init__.py 注册表 docstring 的收口口径）；
- uvicorn 标准库 logger 在 lifespan 内保持关闭（dictConfig 重置后的再关闭，回归守卫）。

外部依赖全 mock（DB 走 session 假体、CRON_TASKS 换假任务）——零网络。
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

import pytest
from sqlalchemy.sql.selectable import Select

from app import main
from app.crons import CronTask
from app.exception import ConfigCenterException


# ---- 假体：最小 AsyncSession / 实体行（零网络，只记录调用面）----


class _FakeTurn:
    """最小 turns 实体行假体：只暴露清理会触碰的两个字段。"""

    def __init__(self, status: str) -> None:
        self.status = status
        self.error: object = None


class _FakeScalars:
    def __init__(self, turns: list[_FakeTurn]) -> None:
        self._turns = turns

    def all(self) -> list[_FakeTurn]:
        return self._turns


class _FakeSession:
    """最小异步会话假体：记录 scalars/scalar 语句与 commit/close 调用，可选注入异常。

    scalars() 直接返回实体行序列（实现走 AsyncSession.scalars() 实体级变更，
    而非 execute().scalars() 两段式）——假体同构，仅暴露实现消费的最小面；
    scalar() 为 KB 重入队只读计数查询（B16）按序弹出 scalar_values。
    """

    def __init__(
        self,
        turns: list[_FakeTurn] | None = None,
        exc: Exception | None = None,
        scalar_values: list[int] | None = None,
    ) -> None:
        self.statements: list[object] = []
        self.commits = 0
        self.closed = False
        self._turns = turns if turns is not None else []
        self._exc = exc
        self._scalar_values = list(scalar_values) if scalar_values is not None else []

    async def scalars(self, statement: object) -> _FakeScalars:
        if self._exc is not None:
            raise self._exc
        self.statements.append(statement)
        return _FakeScalars(list(self._turns))

    async def scalar(self, statement: object) -> int:
        if self._exc is not None:
            raise self._exc
        self.statements.append(statement)
        return self._scalar_values.pop(0) if self._scalar_values else 0

    async def commit(self) -> None:
        self.commits += 1

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *args: object) -> bool:
        self.closed = True
        return False


def _patch_session_factory(
    monkeypatch: pytest.MonkeyPatch, session: _FakeSession
) -> None:
    """把 main.get_session_factory 换成恒返假会话的工厂（mock DB 路径的唯一缝）。"""
    monkeypatch.setattr(main, "get_session_factory", lambda: lambda: session)


async def _noop_cleanup() -> int:
    return 0


# ---- 孤儿轮清理（mock DB 路径）----


async def test_cleanup_orphan_turns_updates_running_queued_to_failed(
    monkeypatch: pytest.MonkeyPatch,
):
    """running/queued → failed：turns ORM 实体级变更（select 表达式全参数绑定）。

    查询侧 WHERE 状态集 = {running, queued}（data-model.md §4，v1.5 起 queued
    同口径）；变更侧 = status=failed + error 载荷（进程重启语义）；一次 commit、
    会话关闭、返回行数。绑定参数断言按值收集——不钉 SQLAlchemy 自动生成的参数名。
    """
    session = _FakeSession(
        turns=[_FakeTurn("running"), _FakeTurn("queued"), _FakeTurn("running")]
    )
    _patch_session_factory(monkeypatch, session)

    cleaned = await main._cleanup_orphan_turns()

    assert cleaned == 3
    assert session.commits == 1
    assert session.closed is True
    assert len(session.statements) == 1

    stmt = session.statements[0]
    assert isinstance(stmt, Select)
    assert stmt.column_descriptions[0]["entity"] is main.Turn  # turns ORM 实体

    compiled = stmt.compile()
    assert str(compiled).startswith("SELECT")  # 实体查询，非字符串拼接形态
    # WHERE 状态集：IN 列表可能渲染为单列表参数或展开多参数，拍平后按值断言
    flat_params: list[object] = []
    for value in compiled.params.values():
        if isinstance(value, (list, tuple)):
            flat_params.extend(value)
        else:
            flat_params.append(value)
    assert "running" in flat_params and "queued" in flat_params

    for turn in session._turns:  # 变更侧：实体字段就地置终态
        assert turn.status == "failed"
        assert turn.error is main._ORPHAN_TURN_ERROR


def test_orphan_turn_error_payload_matches_contract_shape():
    """error 载荷 = {code, message, stage_key}（turns.error 契约形态）。

    code 取错误码表兜底 500001（api.md §0 冻结表无「进程重启」专属码，不私增）；
    message 用户可读中文、指向重问（api.md §7.3 第 4 条「用户重问」口径）。
    """
    assert set(main._ORPHAN_TURN_ERROR) == {"code", "message", "stage_key"}
    assert main._ORPHAN_TURN_ERROR["code"] == "500001"
    assert main._ORPHAN_TURN_ERROR["message"]  # 非空用户可读消息


async def test_cleanup_orphan_turns_propagates_db_failure(
    monkeypatch: pytest.MonkeyPatch,
):
    """DB 失败自钩子外抛（钩子保持纯语义），由 lifespan 统一捕获——不 commit。"""
    session = _FakeSession(exc=RuntimeError("db down"))
    _patch_session_factory(monkeypatch, session)

    with pytest.raises(RuntimeError, match="db down"):
        await main._cleanup_orphan_turns()
    assert session.commits == 0


# ---- KB 队列重入队启动钩子（M3/B16，data-model.md §4 :608；seam——真队列消费归 B17/B20）----


async def _noop_kb_requeue() -> tuple[int, int]:
    return (0, 0)


def test_kb_requeue_status_constants_match_contract():
    """IN 列表常量与 data-model.md §4 :608 逐字一致（漏改则重启静默卡死——契约注）。

    kb_documents：六态中四个中间态 + pending（ready/failed 终态不入列）；
    kb_import_jobs：四态中 pending/running（completed/failed 终态不入列；
    pending=已建未启动的任务行也须恢复——§1.17）。逐字断言 = 与 api.md §4.1
    v1.30「pending + normalizing/chunking/indexing」同批钉死。
    """
    assert main._KB_REQUEUE_STATUSES == (
        "pending",
        "normalizing",
        "chunking",
        "indexing",
    )
    assert main._KB_JOB_REQUEUE_STATUSES == ("pending", "running")


async def test_requeue_kb_work_counts_nonterminal_rows(monkeypatch: pytest.MonkeyPatch):
    """两个只读计数查询（kb_documents 中间态 / kb_import_jobs pending+running）→
    返回 (docs, jobs)；零 commit（seam 只登记、不造半成品 worker 零状态变更）。"""
    session = _FakeSession(scalar_values=[3, 1])
    _patch_session_factory(monkeypatch, session)

    docs, jobs = await main._requeue_kb_work()

    assert (docs, jobs) == (3, 1)
    assert session.commits == 0  # 只读计数：无状态变更、无 commit
    assert session.closed is True
    assert len(session.statements) == 2

    expected_tables = ("kb_documents", "kb_import_jobs")
    for stmt, table, statuses in (
        (session.statements[0], expected_tables[0], main._KB_REQUEUE_STATUSES),
        (session.statements[1], expected_tables[1], main._KB_JOB_REQUEUE_STATUSES),
    ):
        assert isinstance(stmt, Select)
        compiled = stmt.compile()
        sql = str(compiled).lower()
        assert f"from {table}" in sql  # 计数查询指向对应表
        assert "count(" in sql  # 计数形态（seam 只计数不取行）
        # WHERE 状态集按值断言（IN 列表可能展开多参数，拍平后按值核对）
        flat_params: list[object] = []
        for value in compiled.params.values():
            if isinstance(value, (list, tuple)):
                flat_params.extend(value)
            else:
                flat_params.append(value)
        assert set(statuses) <= set(flat_params)


async def test_requeue_kb_work_propagates_db_failure(monkeypatch: pytest.MonkeyPatch):
    """DB 失败自钩子外抛（钩子保持纯语义），由 lifespan 统一捕获——只读零 commit。"""
    session = _FakeSession(exc=RuntimeError("db down"))
    _patch_session_factory(monkeypatch, session)

    with pytest.raises(RuntimeError, match="db down"):
        await main._requeue_kb_work()
    assert session.commits == 0


# ---- lifespan 接线：B2 启动序基础设施假体（资产中心 / EventBus / seq 种入）----


def _patch_lifespan_infra(
    monkeypatch: pytest.MonkeyPatch,
    *,
    events: list[str] | None = None,
    asset_exc: Exception | None = None,
    bus_exc: Exception | None = None,
    pipeline_exc: Exception | None = None,
    memory_store_exc: Exception | None = None,
) -> list[str]:
    """patch main 命名空间的 B2 接线与 KB 入库 worker 缝并按调用序记录（启动/关停
    顺序断言的数据面）。

    返回 events 记录：asset_center:start / event_bus:start / thread_scheduler:start /
    seed_seq / memory_store:start / kb_pipeline:start / bus:close / center:close；关停
    逆序（cron 取消 → kb_pipeline:stop → import_worker:stop → memory_store:stop →
    checkpointer:close → bus:close → center:close）由 cron 假体向同一列表追加
    "cron:cancelled" 佐证。pipeline_exc 模拟 KB worker 启动失败（best-effort 口径）。
    """
    log = events if events is not None else []

    class _FakeCenter:
        async def close(self) -> None:
            log.append("center:close")

    class _FakeBus:
        async def close(self) -> None:
            log.append("bus:close")

    class _FakeMemoryRuntime:
        """langgraph store 运行时假体（M5/MB1 启动钩子缝——失败语义专用参数）。"""

        async def start(self) -> None:
            if memory_store_exc is not None:
                raise memory_store_exc
            log.append("memory_store:start")

        async def stop(self) -> None:
            log.append("memory_store:stop")

    def _get_memory_runtime() -> _FakeMemoryRuntime:
        return _FakeMemoryRuntime()

    async def _close_checkpointer() -> None:
        log.append("checkpointer:close")

    class _FakePipeline:
        """KB 入库 worker 缝假体（start/stop 记录；worker_count 语义由专用测试自建）。"""

        def __init__(self) -> None:
            self.workers: list[asyncio.Task[None]] = []

        async def start(self) -> None:
            if pipeline_exc is not None:
                raise pipeline_exc
            log.append("kb_pipeline:start")

        async def stop(self) -> None:
            for worker in self.workers:
                worker.cancel()
            if self.workers:
                await asyncio.gather(*self.workers, return_exceptions=True)
            self.workers = []
            log.append("kb_pipeline:stop")

    pipeline_holder: list[_FakePipeline] = []

    def _get_kb_pipeline() -> _FakePipeline:
        if not pipeline_holder:
            pipeline_holder.append(_FakePipeline())
        return pipeline_holder[0]

    class _FakeImportWorker:
        """飞书导入 worker 缝假体（G5：lifespan start/stop 生命周期记录）。"""

        async def start(self) -> None:
            log.append("import_worker:start")

        async def stop(self) -> None:
            log.append("import_worker:stop")

    def _get_import_worker() -> _FakeImportWorker:
        return _FakeImportWorker()

    class _FakeExtractionRuntime:
        """memory 抽取 runtime 缝假体（M6 批次 6 MB4——startup_recover/start/stop）。"""

        async def startup_recover(self) -> int:
            log.append("extraction_recover")
            return 0

        def start(self) -> None:
            log.append("extraction_runtime:start")

        async def stop(self) -> None:
            log.append("extraction_runtime:stop")

    def _get_extraction_runtime() -> _FakeExtractionRuntime:
        return _FakeExtractionRuntime()

    async def _start_asset_center(**_kwargs: object) -> _FakeCenter:
        if asset_exc is not None:
            raise asset_exc
        log.append("asset_center:start")
        return _FakeCenter()

    async def _start_event_bus(**_kwargs: object) -> _FakeBus:
        if bus_exc is not None:
            raise bus_exc
        log.append("event_bus:start")
        return _FakeBus()

    def _start_thread_scheduler() -> object:
        log.append("thread_scheduler:start")
        return object()

    async def _seed_seq_from_db() -> None:
        log.append("seed_seq")

    monkeypatch.setattr(main, "start_asset_center", _start_asset_center)
    monkeypatch.setattr(main, "start_event_bus", _start_event_bus)
    monkeypatch.setattr(main, "start_thread_scheduler", _start_thread_scheduler)
    monkeypatch.setattr(main, "seed_seq_from_db", _seed_seq_from_db)
    monkeypatch.setattr(main, "get_memory_store_runtime", _get_memory_runtime)
    monkeypatch.setattr(main, "close_checkpointer", _close_checkpointer)
    monkeypatch.setattr(main, "get_kb_pipeline", _get_kb_pipeline)
    monkeypatch.setattr(main, "get_import_worker", _get_import_worker)
    monkeypatch.setattr(main, "get_extraction_runtime", _get_extraction_runtime)
    return log


# ---- lifespan 接线：启动钩子 + uvicorn 再关闭 ----


async def test_lifespan_runs_orphan_cleanup_before_yield_and_silences_uvicorn(
    monkeypatch: pytest.MonkeyPatch,
):
    """进入 lifespan：孤儿轮清理与 KB 队列重入队在 yield 前完成（启动即恢复一致
    状态）；uvicorn 标准库 logger 保持关闭（dictConfig 重置后的再关闭回归守卫）。"""
    events: list[str] = []

    async def _stub() -> int:
        events.append("cleanup")
        return 0

    async def _stub_kb() -> tuple[int, int]:
        events.append("kb_requeue")
        return (0, 0)

    monkeypatch.setattr(main, "_cleanup_orphan_turns", _stub)
    monkeypatch.setattr(main, "_requeue_kb_work", _stub_kb)
    monkeypatch.setattr(main, "CRON_TASKS", [])
    _patch_lifespan_infra(monkeypatch, events=events)
    logging.getLogger("uvicorn.error").disabled = False  # 模拟被 uvicorn 配置重置
    logging.getLogger("uvicorn.access").disabled = False

    async with main.app.router.lifespan_context(main.app):
        assert events == [
            "asset_center:start",
            "event_bus:start",
            "thread_scheduler:start",
            "seed_seq",
            "memory_store:start",
            "cleanup",
            "kb_requeue",
            "kb_pipeline:start",
            "import_worker:start",
            "extraction_recover",
            "extraction_runtime:start",
        ]
        assert logging.getLogger("uvicorn.error").disabled is True
        assert logging.getLogger("uvicorn.access").disabled is True


async def test_lifespan_survives_orphan_cleanup_failure(
    monkeypatch: pytest.MonkeyPatch,
):
    """清理失败不阻塞启动：lifespan 捕获记日志，应用照常起跑（best-effort 恢复，
    幂等可重入、下次重启补做；就绪探针如实反映 db 状态，不在此重复判定）；
    KB 队列重入队仍在钩子失败后继续执行（两钩子互相独立、不级联跳过）。"""
    events: list[str] = []

    async def _boom() -> int:
        raise RuntimeError("db down")

    async def _stub_kb() -> tuple[int, int]:
        events.append("kb_requeue")
        return (0, 0)

    monkeypatch.setattr(main, "_cleanup_orphan_turns", _boom)
    monkeypatch.setattr(main, "_requeue_kb_work", _stub_kb)
    monkeypatch.setattr(main, "CRON_TASKS", [])
    _patch_lifespan_infra(monkeypatch, events=events)

    async with asyncio.timeout(5):
        async with main.app.router.lifespan_context(main.app):
            pass  # 能进上下文即启动未被钩子失败阻断
    assert events == [
        "asset_center:start",
        "event_bus:start",
        "thread_scheduler:start",
        "seed_seq",
        "memory_store:start",
        "kb_requeue",  # 后续钩子不被前面失败级联跳过
        "kb_pipeline:start",
        "import_worker:start",
        "extraction_recover",
        "extraction_runtime:start",
        # 上下文退出后的关停逆序（cron 空 → 抽取 runtime → 双 worker.stop →
        # store/checkpointer 收口 → bus/center close）
        "extraction_runtime:stop",
        "kb_pipeline:stop",
        "import_worker:stop",
        "memory_store:stop",
        "checkpointer:close",
        "bus:close",
        "center:close",
    ]


async def test_lifespan_survives_kb_requeue_failure(monkeypatch: pytest.MonkeyPatch):
    """KB 重入队失败不阻塞启动（best-effort 同孤儿清理口径；真队列消费归
    B17/B20 worker，本钩子只计数登记）。"""

    async def _boom_kb() -> tuple[int, int]:
        raise RuntimeError("kb db down")

    monkeypatch.setattr(main, "_cleanup_orphan_turns", _noop_cleanup)
    monkeypatch.setattr(main, "_requeue_kb_work", _boom_kb)
    monkeypatch.setattr(main, "CRON_TASKS", [])
    _patch_lifespan_infra(monkeypatch)

    async with asyncio.timeout(5):
        async with main.app.router.lifespan_context(main.app):
            pass  # 能进上下文即启动未被钩子失败阻断


async def test_lifespan_memory_store_setup_failure_rejects_startup(
    monkeypatch: pytest.MonkeyPatch,
):
    """langgraph store setup 失败=拒启动（M5/MB1：schema provisioning 失败属部署级
    失败，与 alembic 同级——失败不静默，原样上抛；幂等可重入，重启即补做）。"""

    monkeypatch.setattr(main, "_cleanup_orphan_turns", _noop_cleanup)
    monkeypatch.setattr(main, "_requeue_kb_work", _noop_kb_requeue)
    monkeypatch.setattr(main, "CRON_TASKS", [])
    _patch_lifespan_infra(
        monkeypatch, memory_store_exc=RuntimeError("provisioning failed")
    )

    with pytest.raises(RuntimeError, match="provisioning failed"):
        async with main.app.router.lifespan_context(main.app):
            pass  # 未进入上下文即被拒启动


async def test_lifespan_starts_kb_pipeline_workers_and_stops_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
):
    """KB 入库 worker 生产接线（评审 P1 钉正，api.md §4.1「入队 → ready」消费端）：
    lifespan 启动段 spawn worker 池（_workers 非空）、停机段 cancel 收口（池清空）。
    本测试自建带真 asyncio 任务的假体（晚于 _patch_lifespan_infra 的 setattr 覆盖
    同名缝），佐证 start()/stop() 的 worker 生命周期契约。"""
    events: list[str] = []
    _patch_lifespan_infra(monkeypatch, events=events)
    monkeypatch.setattr(main, "_cleanup_orphan_turns", _noop_cleanup)
    monkeypatch.setattr(main, "_requeue_kb_work", _noop_kb_requeue)
    monkeypatch.setattr(main, "CRON_TASKS", [])

    class _FakePipelineWithWorkers:
        def __init__(self) -> None:
            self.workers: list[asyncio.Task[None]] = []

        async def start(self) -> None:
            async def _worker() -> None:
                await asyncio.sleep(3600)

            self.workers = [asyncio.create_task(_worker(), name="kb-worker-fake")]

        async def stop(self) -> None:
            for worker in self.workers:
                worker.cancel()
            if self.workers:
                await asyncio.gather(*self.workers, return_exceptions=True)
            self.workers = []
            events.append("kb_pipeline:stopped_with_drained_pool")

    pipeline = _FakePipelineWithWorkers()
    monkeypatch.setattr(main, "get_kb_pipeline", lambda: pipeline)

    async with asyncio.timeout(5):
        async with main.app.router.lifespan_context(main.app):
            assert pipeline.workers  # lifespan 后 worker 已启动（评审建议断言面）
    assert pipeline.workers == []  # 停机收口：池已清空
    assert "kb_pipeline:stopped_with_drained_pool" in events
    # 关停逆序佐证：worker 池收口先于 EventBus/资产中心 close
    assert events.index("kb_pipeline:stopped_with_drained_pool") < events.index(
        "bus:close"
    )


async def test_lifespan_survives_kb_pipeline_start_failure(
    monkeypatch: pytest.MonkeyPatch,
):
    """KB worker 启动失败不阻塞启动（best-effort 同孤儿清理/重入队口径）：
    lifespan 捕获记日志，应用照常起跑；停机段 stop 对半建实例仍安全收口。"""
    events: list[str] = []
    _patch_lifespan_infra(
        monkeypatch,
        events=events,
        pipeline_exc=RuntimeError("kb worker spawn failed"),
    )
    monkeypatch.setattr(main, "_cleanup_orphan_turns", _noop_cleanup)
    monkeypatch.setattr(main, "_requeue_kb_work", _noop_kb_requeue)
    monkeypatch.setattr(main, "CRON_TASKS", [])

    async with asyncio.timeout(5):
        async with main.app.router.lifespan_context(main.app):
            assert "kb_pipeline:start" not in events  # start 失败零记录
    # 停机段对半建实例安全收口（stop 先于 bus/center close）——导入 worker 独立
    # try 块，不受 KB 入库 worker 失败级联（各自 best-effort）；store/checkpointer
    # 收口随后（M5/MB1 关停序）
    assert events == [
        "asset_center:start",
        "event_bus:start",
        "thread_scheduler:start",
        "seed_seq",
        "memory_store:start",
        "import_worker:start",
        "extraction_recover",
        "extraction_runtime:start",
        "extraction_runtime:stop",
        "kb_pipeline:stop",
        "import_worker:stop",
        "memory_store:stop",
        "checkpointer:close",
        "bus:close",
        "center:close",
    ]


# ---- lifespan 接线：B2 启动序（资产中心 → EventBus → 调度器 → seq 种入）与关停逆序 ----


async def test_lifespan_wires_infra_in_order_and_teardown_reverses(
    monkeypatch: pytest.MonkeyPatch,
):
    """启动序：资产中心 → EventBus → ThreadScheduler → seed_seq → langgraph store
    setup（M5/MB1）→ 孤儿轮清理 → KB 重入队 → KB 入库 worker 启动（yield 前）；
    关停逆序：KB worker.stop → import_worker.stop → memory_store.stop →
    checkpointer.close → EventBus.close → 资产中心.close（ThreadScheduler 无常驻
    任务零收口）。"""
    events: list[str] = []
    _patch_lifespan_infra(monkeypatch, events=events)
    monkeypatch.setattr(main, "_cleanup_orphan_turns", _noop_cleanup)

    async def _stub_kb() -> tuple[int, int]:
        events.append("kb_requeue")
        return (0, 0)

    monkeypatch.setattr(main, "_requeue_kb_work", _stub_kb)
    monkeypatch.setattr(main, "CRON_TASKS", [])

    async with asyncio.timeout(5):
        async with main.app.router.lifespan_context(main.app):
            assert events == [
                "asset_center:start",
                "event_bus:start",
                "thread_scheduler:start",
                "seed_seq",
                "memory_store:start",
                "kb_requeue",
                "kb_pipeline:start",
                "import_worker:start",
                "extraction_recover",
                "extraction_runtime:start",
            ]
    assert events == [
        "asset_center:start",
        "event_bus:start",
        "thread_scheduler:start",
        "seed_seq",
        "memory_store:start",
        "kb_requeue",
        "kb_pipeline:start",
        "import_worker:start",
        "extraction_recover",
        "extraction_runtime:start",
        "extraction_runtime:stop",
        "kb_pipeline:stop",
        "import_worker:stop",
        "memory_store:stop",
        "checkpointer:close",
        "bus:close",
        "center:close",
    ]


async def test_lifespan_shutdown_order_cron_before_bus_before_center(
    monkeypatch: pytest.MonkeyPatch,
):
    """关停逆序（ask 口径）：cron 取消 → KB 入库 worker.stop → event_bus.close()
    → asset_center.close()。

    先等 cron 任务起跑再退出——取消未起跑的任务体不执行（except 不触发），
    无法佐证「取消信号送达任务体」的优雅取消语义。"""
    events: list[str] = []
    _patch_lifespan_infra(monkeypatch, events=events)
    started = asyncio.Event()

    async def _sleepy() -> None:
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            events.append("cron:cancelled")  # 取消信号送达任务体（优雅取消语义）
            raise

    monkeypatch.setattr(main, "_cleanup_orphan_turns", _noop_cleanup)
    monkeypatch.setattr(main, "_requeue_kb_work", _noop_kb_requeue)
    monkeypatch.setattr(
        main,
        "CRON_TASKS",
        [CronTask(name="unit_fake", interval_seconds=3600, coroutine_factory=_sleepy)],
    )

    async with asyncio.timeout(5):
        async with main.app.router.lifespan_context(main.app):
            await asyncio.wait_for(started.wait(), timeout=2)
    assert events[-8:] == [
        "cron:cancelled",
        "extraction_runtime:stop",
        "kb_pipeline:stop",
        "import_worker:stop",
        "memory_store:stop",
        "checkpointer:close",
        "bus:close",
        "center:close",
    ]


async def test_lifespan_asset_center_failure_propagates(monkeypatch: pytest.MonkeyPatch):
    """启动失败不静默吞掉：production L4 的 ConfigCenterException（503001）拒启动语义——
    异常从 lifespan 上抛（FastAPI 启动失败退出），不进入应用运行态。"""
    events: list[str] = []
    _patch_lifespan_infra(
        monkeypatch, events=events, asset_exc=ConfigCenterException("配置中心不可达且无缓存")
    )
    with pytest.raises(ConfigCenterException):
        async with main.app.router.lifespan_context(main.app):
            pass  # pragma: no cover —— 启动失败不应进入运行态
    assert events == []  # fail-fast：后续组件零启动


async def test_lifespan_bus_failure_still_closes_asset_center(
    monkeypatch: pytest.MonkeyPatch,
):
    """部分启动失败：已启动的资产中心仍被收口（不泄漏客户端），异常原样上抛。"""
    events: list[str] = []
    _patch_lifespan_infra(monkeypatch, events=events, bus_exc=RuntimeError("bus down"))
    with pytest.raises(RuntimeError, match="bus down"):
        async with main.app.router.lifespan_context(main.app):
            pass  # pragma: no cover —— 启动失败不应进入运行态
    assert events == ["asset_center:start", "center:close"]


# ---- lifespan 接线：周期任务注册 / 优雅取消 / 失败重试 ----


def _patch_cron_tasks(
    monkeypatch: pytest.MonkeyPatch,
    factory: Callable[[], Awaitable[None]],
    interval_seconds: int = 3600,
) -> None:
    _patch_lifespan_infra(monkeypatch)
    monkeypatch.setattr(main, "_cleanup_orphan_turns", _noop_cleanup)
    monkeypatch.setattr(main, "_requeue_kb_work", _noop_kb_requeue)
    monkeypatch.setattr(
        main,
        "CRON_TASKS",
        [
            CronTask(
                name="unit_fake",
                interval_seconds=interval_seconds,
                coroutine_factory=factory,
            )
        ],
    )


async def test_lifespan_registers_cron_tasks_with_immediate_first_run(
    monkeypatch: pytest.MonkeyPatch,
):
    """进入 lifespan 即注册周期任务并立即执行首轮（factory() → await → sleep 口径，
    注册表 docstring 的调度语义；interval 3600s 不可能在测试内二次触发）。"""
    first_run = asyncio.Event()

    async def _job() -> None:
        first_run.set()

    _patch_cron_tasks(monkeypatch, _job)

    async with asyncio.timeout(5):
        async with main.app.router.lifespan_context(main.app):
            await asyncio.wait_for(first_run.wait(), timeout=2)


async def test_lifespan_cancels_cron_tasks_gracefully_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
):
    """停机优雅取消：CancelledError 送达任务体内、不外泄（gather 收口后上下文才退）。"""
    started = asyncio.Event()
    state: dict[str, bool] = {"cancelled": False}

    async def _sleepy() -> None:
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    _patch_cron_tasks(monkeypatch, _sleepy)

    async with asyncio.timeout(5):
        async with main.app.router.lifespan_context(main.app):
            await asyncio.wait_for(started.wait(), timeout=2)
    assert state["cancelled"] is True


async def test_cron_loop_survives_task_exception_and_retries_next_cycle(
    monkeypatch: pytest.MonkeyPatch,
):
    """任务异常不中断循环：记日志后进入下个周期重试（interval=0 → sleep(0) 让出
    事件循环即调度下一轮，行为与真实间隔一致、测试零等待）。"""
    calls: list[int] = []

    async def _flaky() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")

    _patch_cron_tasks(monkeypatch, _flaky, interval_seconds=0)

    async with asyncio.timeout(5):
        async with main.app.router.lifespan_context(main.app):
            await asyncio.sleep(0.05)
    assert len(calls) >= 2
