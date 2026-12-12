"""integration 层：MB4 抽取管道八步全链 + trigger A + startup_recover（M6 批次 6；
requires_db；真库真 store（确定性嵌入）+ 假 LLM——零网关依赖）。

run_job 直驱（worker 循环不启——确定性单线程执行）；LLM 假体按脚本出队 AIMessage
（json 文本 + usage_metadata），bind(response_format=...) 形态记录断言（M5 b0 探针
形态 B 先例）。

覆盖面：
- 八步逐门：schema 门丢弃不落库 / PII 门整条丢弃+占位覆写落库零原文 / 置信门 /
  批内 hash 去重 / 相似检索进 consolidate 输入 / consolidate 四操作仲裁（ADD /
  UPDATE=旧条 superseded+superseded_by / DELETE=软失效 stale 零物理删除 / NOOP）
  / aput+审计（actor=pipeline 挂 job_id）+ profile_update（开关门+PII 整版不写入）；
- HITL 冲突门：hybrid 门命中 → 新条 pending_review（review.against/deadline）旧条
  保持 current；UPDATE new_text PII 命中 → 该 op 不执行；
- 无痕输入物理过滤（执行时点二次防线）；usage 回写（total_tokens/cost_usd=None 沿
  M2 先例）；失败语义（LLM 异常 → failed + error 载体）；
- trigger A idle：增量构造过滤无痕/rolled_back、全无痕 → skipped、空增量不入队、
  活动任务互斥、进行中轮互斥；startup_recover：running→pending 复位+全量入队。
"""
import json
import uuid
from datetime import UTC, datetime

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select

from app.core.config import common_settings
from app.db.models import MemoryEvent, MemoryExtractionJob, Thread, Turn
from app.db.session import get_session_factory
from app.schemas.memory import MemoryItemValue
from app.services.memory_extraction_service import MemoryExtractionService
from test.integration.test_m5_memory_infra import (
    _clean_memory_tables,
    _clean_store_namespace,
    _install_fake_embedder,
)

pytestmark = pytest.mark.requires_db

_DEFAULT_SPEC: dict = {
    "memory": {
        "extraction": {
            "trigger_idle_minutes": 5,
            "candidate_min_confidence": 0.7,
            "similar_top_k": 5,
            "answer_head_chars": 500,
        },
        "conflict": {
            "policy": "hybrid",
            "ask_user_timeout_days": 7,
            "gate_importance_min": 0.8,
            "gate_categories": ["fact", "style"],
        },
    }
}


def _candidate(**overrides):
    base = {
        "kind": "episodic",
        "text": "用户的主力技术栈是 Vue3 与 FastAPI",
        "subject": "用户",
        "predicate": "主力技术栈",
        "object": "Vue3 与 FastAPI",
        "directive": None,
        "scope": None,
        "category": "fact",
        "importance": 0.9,
        "confidence": 0.85,
        "effective_at": None,
        "expires_at": None,
    }
    base.update(overrides)
    return base


class _FakeModel:
    """chat-speed 假体：bind 形态记录 + ainvoke 按脚本出队（usage_metadata 累计源）。"""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.bound: list[dict] = []
        self.prompts: list[str] = []
        self.run_names: list[str | None] = []

    def bind(self, **kwargs):  # 形态 B：response_format json_schema 绑定
        self.bound.append(kwargs)
        return self

    async def ainvoke(self, prompt_text, config=None):
        self.prompts.append(str(prompt_text))
        self.run_names.append((config or {}).get("run_name"))
        content = self._responses.pop(0) if self._responses else '{"candidates":[]}'
        return AIMessage(
            content=content,
            usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        )


def _make_model(responses: list[str]) -> _FakeModel:
    return _FakeModel(responses)


async def _seed_thread_turns(specs: list[dict]) -> tuple[Thread, list[Turn]]:
    uid = uuid.UUID(common_settings.default_user_id)
    factory = get_session_factory()
    thread = Thread(user_id=uid, title="MB4 管道测试线程")
    async with factory() as session:
        session.add(thread)
        await session.flush()
        rows = []
        for spec in specs:
            row = Turn(
                thread_id=thread.id,
                user_id=uid,
                mode="fast",
                status=spec.get("status", "completed"),
                query=spec.get("query", "问题"),
                answer_md=spec.get("answer_md", "答案"),
                chat_model_key="qwen",
                model_name="test-model",
                incognito=bool(spec.get("incognito", False)),
                cancel_reason=spec.get("cancel_reason"),
            )
            session.add(row)
            rows.append(row)
        await session.flush()
        await session.commit()
        return thread, rows


async def _seed_job(thread_id, input_turn_ids, *, trigger="manual", status="pending") -> str:
    factory = get_session_factory()
    async with factory() as session:
        row = MemoryExtractionJob(
            user_id=uuid.UUID(common_settings.default_user_id),
            thread_id=thread_id,
            trigger_type=trigger,
            status=status,
            input_turn_ids=[str(t) for t in input_turn_ids],
        )
        session.add(row)
        await session.flush()
        await session.commit()
        return str(row.id)


async def _load_job(job_id: str) -> MemoryExtractionJob | None:
    factory = get_session_factory()
    async with factory() as session:
        return await session.get(MemoryExtractionJob, uuid.UUID(job_id))


async def _load_events() -> list[MemoryEvent]:
    factory = get_session_factory()
    async with factory() as session:
        return (await session.scalars(select(MemoryEvent))).all()


async def _store_items(store, uid: str) -> list:
    return await store.asearch(("users", uid, "memories"), limit=10000)


def _service(store, *, spec=None, model=None):
    factory = get_session_factory()

    async def _fresh_session():
        return factory()

    return MemoryExtractionService(
        None,  # run_job 走自管短事务（worker 形态）——请求面方法不用本服务
        store,
        session_factory=factory,
        spec_payload_provider=lambda: (spec if spec is not None else _DEFAULT_SPEC),
        model_factory=lambda: model,
    )


@pytest.fixture
async def pipeline_runtime(migrated_db, monkeypatch: pytest.MonkeyPatch):
    _install_fake_embedder(monkeypatch)
    from app.db.langgraph_store import MemoryStoreRuntime

    runtime = MemoryStoreRuntime()
    await runtime.start()
    seeded: list[tuple[object, list]] = []
    try:
        yield runtime
    finally:
        await _clean_memory_tables()  # 先清记忆四表（jobs FK→threads——后删线程防 FK）
        factory = get_session_factory()
        async with factory() as session:
            for model, ids in reversed(seeded):
                for row_id in ids:
                    row = await session.get(model, row_id)
                    if row is not None:
                        await session.delete(row)
            await session.commit()
        await _clean_store_namespace(runtime.store, common_settings.default_user_id)


class TestEightStepPipeline:
    async def test_add_happy_path_store_audit_applied_usage(
        self, pipeline_runtime
    ) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        thread, turns = await _seed_thread_turns([{"query": "用什么技术栈？"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        extract = json.dumps({"candidates": [_candidate()]})
        consolidate = json.dumps(
            [{"op": "ADD", "target_key": None, "new_text": None, "reason": "新事实无冲突"}]
        )
        model = _make_model([extract, consolidate])
        await _service(store, model=model).run_job(job_id)
        job = await _load_job(job_id)
        assert job.status == "completed"
        assert job.started_at is not None and job.finished_at is not None
        items = await _store_items(store, uid)
        assert len(items) == 1
        value = MemoryItemValue.model_validate(dict(items[0].value))
        assert value.origin == "extracted"
        assert value.validity == "current"
        assert value.thread_id == thread.id
        assert value.source_turn_ids == [turns[0].id]  # v1.8 证据链：extracted 必填
        # 审计：op=add actor=pipeline 挂 job_id
        events = [e for e in await _load_events() if e.actor == "pipeline"]
        assert len(events) == 1
        assert events[0].op == "add"
        assert events[0].actor == "pipeline"
        assert str(events[0].job_id) == job_id
        assert events[0].after is not None and events[0].before is None
        # applied 摘要 + usage 回写 + candidates 落库（过 PII 门后形态）
        assert [a["op"] for a in job.applied] == ["ADD"]
        assert job.applied[0]["reason"] == "新事实无冲突"
        assert job.usage["total_tokens"] == 240  # extract+consolidate 两次累计
        assert job.usage["cost_usd"] is None  # USD 通道不可得（M2 先例）
        assert len(job.candidates) == 1
        # Langfuse per-job 面：两次调用 run_name 命名 observation
        assert model.run_names == ["memory.extract", "memory.consolidate"]
        assert model.bound and "response_format" in model.bound[0]

    async def test_add_written_value_carries_kind_from_candidate(self, pipeline_runtime) -> None:
        """缺陷修复（2026-12-11）：写入条目 kind 不得丢失——raw 候选 kind=episodic 经
        aput 落库后须在场（mdq3 评测器 written schema 硬判 kind 非 None；修复前
        _aput_extracted 构造 value 未带 kind → store value 缺键、评测器判 schema 非法）。"""
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        thread, turns = await _seed_thread_turns([{"query": "用什么技术栈？"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        model = _make_model(
            [
                json.dumps({"candidates": [_candidate()]}),
                json.dumps([{"op": "ADD", "target_key": None, "new_text": None, "reason": "新事实"}]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        items = await _store_items(store, uid)
        assert len(items) == 1
        assert dict(items[0].value).get("kind") == "episodic"

    async def test_update_preserves_candidate_kind_on_new_value(self, pipeline_runtime) -> None:
        """缺陷修复（2026-12-11）：UPDATE 新条 kind 从候选带过（new_text 更新不抹 kind）——
        procedural 候选 UPDATE 后新 current 条 kind 须为 procedural（旧条 superseded 不变）。"""
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        old_id = await _seed_manual_item(store, uid, "回答时用中文")
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        candidate = _candidate(
            kind="procedural",
            subject=None,
            predicate=None,
            object=None,
            directive="回答时始终用中文",
            scope="global",
            text="回答时始终用中文",
            category="language",
            importance=0.6,  # <0.8 且 category 非 gate 类 → 直裁 supersede（不走 HITL）
        )
        model = _make_model(
            [
                json.dumps({"candidates": [candidate]}),
                json.dumps([{"op": "UPDATE", "target_key": old_id,
                             "new_text": "回答时始终用中文", "reason": "指令细化"}]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        items = {str(i.key): dict(i.value) for i in await _store_items(store, uid)}
        assert len(items) == 2
        new_value = items[new_key_of(items, old_id)]
        assert new_value.get("kind") == "procedural"
        assert items[old_id].get("validity") == "superseded"

    async def test_consolidate_wrapped_form_consumed_end_to_end(self, pipeline_runtime) -> None:
        """评审 f2 端到端锁死（包裹形态负例）：模型遵 memory.consolidate 提示词
        教形输出 ``{"decisions":[...]}``（提示词=模型唯一可靠可见形态指令——SYS-1
        json_schema 被上游忽略）时，决策不得整批静默丢弃——ADD 照常应用、审计
        照常落、job 照常 completed 且 applied 非空。修复前本用例红（applied=[]）。"""
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        thread, turns = await _seed_thread_turns([{"query": "用什么技术栈？"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        extract = json.dumps({"candidates": [_candidate()]})
        # 包裹形=提示词教形（consolidate.txt:2 逐字形态）；裸数组形态由上一用例覆盖
        consolidate = json.dumps(
            {
                "decisions": [
                    {"op": "ADD", "target_key": None, "new_text": None, "reason": "包裹形回归锁"}
                ]
            }
        )
        model = _make_model([extract, consolidate])
        await _service(store, model=model).run_job(job_id)
        job = await _load_job(job_id)
        assert job.status == "completed"
        assert [a["op"] for a in job.applied] == ["ADD"]
        assert job.applied[0]["reason"] == "包裹形回归锁"
        items = await _store_items(store, uid)
        assert len(items) == 1  # 决策被消费：extracted 条目真落 store
        value = MemoryItemValue.model_validate(dict(items[0].value))
        assert value.origin == "extracted" and value.validity == "current"
        events = [e for e in await _load_events() if e.actor == "pipeline"]
        assert len(events) == 1 and events[0].op == "add"

    async def test_schema_gate_drops_and_not_persisted(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        extract = json.dumps(
            {"candidates": [_candidate(subject=None), _candidate()]}
        )
        consolidate = json.dumps([])
        model = _make_model([extract, consolidate])
        await _service(store, model=model).run_job(job_id)
        job = await _load_job(job_id)
        assert job.status == "completed"
        # schema 门丢弃候选不落库；schema 存活候选落库（过 PII 门后形态）
        assert len(job.candidates) == 1
        assert job.candidates[0]["kind"] == "episodic"
        assert await _store_items(store, uid) == []
        assert [e for e in await _load_events() if e.actor == "pipeline"] == []

    async def test_pii_gate_drops_and_persists_sanitized(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        dirty = _candidate(
            text="用户的手机号是 13812345678",
            subject="用户",
            predicate="手机号",
            object="13812345678",
        )
        model = _make_model(
            [json.dumps({"candidates": [dirty]}), json.dumps([])]
        )
        await _service(store, model=model).run_job(job_id)
        job = await _load_job(job_id)
        assert job.status == "completed"
        assert await _store_items(store, uid) == []  # 命中候选不进管线
        assert [e for e in await _load_events() if e.actor == "pipeline"] == []  # PII 拦截不落审计（§4.3 注）
        assert len(job.candidates) == 1
        blob = json.dumps(job.candidates, ensure_ascii=False)
        assert "13812345678" not in blob  # 零 PII 原文落库
        assert job.applied == []

    async def test_confidence_gate_below_threshold(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        model = _make_model(
            [
                json.dumps({"candidates": [_candidate(confidence=0.5)]}),
                json.dumps([]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        job = await _load_job(job_id)
        assert job.status == "completed"
        assert await _store_items(store, uid) == []
        # 置信门丢弃候选已过 PII 门 → 落库（评测回放数据源）
        assert len(job.candidates) == 1
        assert [e for e in await _load_events() if e.actor == "pipeline"] == []

    async def test_hash_dedupe_in_batch(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        model = _make_model(
            [
                json.dumps(
                    {"candidates": [_candidate(), _candidate(text=" 用户的主力技术栈是 Vue3 与 FastAPI ")]}
                ),
                json.dumps([{"op": "ADD", "target_key": None, "new_text": None,
                             "reason": "首见"}]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        items = await _store_items(store, uid)
        assert len(items) == 1  # 批内同文本只落一条
        job = await _load_job(job_id)
        assert [a["op"] for a in job.applied] == ["ADD"]

    async def test_update_supersedes_old_and_links_new(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        # 既有条目（旧事实）
        old_id = await _seed_manual_item(store, uid, "用户主力技术栈是 Vue2")
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        model = _make_model(
            [
                json.dumps({"candidates": [_candidate(
                    text="用户主力技术栈升级到 Vue3 与 FastAPI",
                    importance=0.6, category="interest",
                )]}),
                json.dumps([{"op": "UPDATE", "target_key": old_id,
                             "new_text": "用户主力技术栈升级到 Vue3 与 FastAPI",
                             "reason": "信息更新"}]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        items = {str(i.key): dict(i.value) for i in await _store_items(store, uid)}
        assert len(items) == 2
        old_value = MemoryItemValue.model_validate(items[old_id])
        new_value = MemoryItemValue.model_validate(
            [v for k, v in items.items() if k != old_id][0]
        )
        assert old_value.validity == "superseded"
        assert str(old_value.superseded_by) == new_key_of(items, old_id)
        assert new_value.validity == "current"
        events = [e for e in await _load_events() if e.actor == "pipeline"]
        ops = sorted(e.op for e in events)
        assert ops == ["add", "update"]  # 旧条翻转 + 新条写入
        assert all(e.actor == "pipeline" for e in events)

    async def test_update_below_update_min_confidence_op_not_executed(
        self, pipeline_runtime
    ) -> None:
        """冻结契约辅助防线（memory-data-model §11 MDQ-4 破坏性不对称 / :345 逐字
        「AUDN UPDATE 需 update_min_confidence(0.85)」）：置信 0.7~0.85 区间的候选
        不得执行 UPDATE（无 supersede、无 pending、旧条原状自愈零风险）；applied
        留痕供审计可见。"""
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        old_id = await _seed_manual_item(store, uid, "用户主力技术栈是 Vue2")
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        model = _make_model(
            [
                json.dumps({"candidates": [_candidate(
                    text="用户主力技术栈升级到 Vue3 与 FastAPI",
                    importance=0.6, category="interest",
                    confidence=0.75,  # ≥candidate_min_confidence(0.7) 但 <update_min_confidence(0.85)
                )]}),
                json.dumps([{"op": "UPDATE", "target_key": old_id,
                             "new_text": "用户主力技术栈升级到 Vue3 与 FastAPI",
                             "reason": "信息更新"}]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        items = {str(i.key): dict(i.value) for i in await _store_items(store, uid)}
        # 该 op 不执行：旧条保持 current（零 supersede）、零新条、零 pending_review
        assert len(items) == 1
        assert MemoryItemValue.model_validate(items[old_id]).validity == "current"
        assert [e for e in await _load_events() if e.actor == "pipeline"] == []
        job = await _load_job(job_id)
        assert [a["op"] for a in job.applied] == ["UPDATE"]  # 决策留痕（执行被置信门拦）
        assert "update_min_confidence" in job.applied[0]["reason"]

    async def test_update_boundary_confidence_executes(self, pipeline_runtime) -> None:
        """边界自洽：confidence=0.85（=update_min_confidence）照常执行直裁 UPDATE。"""
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        old_id = await _seed_manual_item(store, uid, "用户主力技术栈是 Vue2")
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        model = _make_model(
            [
                json.dumps({"candidates": [_candidate(
                    text="用户主力技术栈升级到 Vue3 与 FastAPI",
                    importance=0.6, category="interest",
                    confidence=0.85,
                )]}),
                json.dumps([{"op": "UPDATE", "target_key": old_id,
                             "new_text": "用户主力技术栈升级到 Vue3 与 FastAPI",
                             "reason": "信息更新"}]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        items = {str(i.key): dict(i.value) for i in await _store_items(store, uid)}
        assert len(items) == 2
        assert MemoryItemValue.model_validate(items[old_id]).validity == "superseded"

    async def test_update_new_text_pii_hit_op_not_executed(
        self, pipeline_runtime
    ) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        old_id = await _seed_manual_item(store, uid, "用户主力技术栈是 Vue2")
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        model = _make_model(
            [
                json.dumps({"candidates": [_candidate(importance=0.6, category="interest")]}),
                json.dumps([{"op": "UPDATE", "target_key": old_id,
                             "new_text": "新表述含手机号 13912345678", "reason": "r"}]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        items = {str(i.key): dict(i.value) for i in await _store_items(store, uid)}
        # 该 op 不执行：旧条保持 current、零新条
        assert len(items) == 1
        assert MemoryItemValue.model_validate(items[old_id]).validity == "current"
        assert [e for e in await _load_events() if e.actor == "pipeline"] == []
        job = await _load_job(job_id)
        assert job.applied[0]["op"] == "UPDATE"  # 决策留痕（执行被门拦）

    async def test_delete_soft_invalidates_no_physical_delete(
        self, pipeline_runtime
    ) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        old_id = await _seed_manual_item(store, uid, "用户喜欢喝咖啡")
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        model = _make_model(
            [
                json.dumps({"candidates": [_candidate(
                    text="用户讨厌喝咖啡", subject="用户", predicate="态度",
                    object="咖啡", importance=0.4, category="interest",
                )]}),
                json.dumps([{"op": "DELETE", "target_key": old_id,
                             "new_text": None, "reason": "与旧事实矛盾且无替代表述"}]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        items = {str(i.key): dict(i.value) for i in await _store_items(store, uid)}
        # 软失效：条目保留、validity=stale（系统侧零物理删除）
        assert old_id in items
        assert MemoryItemValue.model_validate(items[old_id]).validity == "stale"
        events = [e for e in await _load_events() if e.actor == "pipeline"]
        assert [e.op for e in events] == ["invalidate"]
        assert events[0].actor == "pipeline"

    async def test_hybrid_conflict_gate_creates_pending_review(
        self, pipeline_runtime, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        old_id = await _seed_manual_item(store, uid, "用户喜欢喝咖啡")
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        model = _make_model(
            [
                json.dumps({"candidates": [_candidate(
                    text="用户讨厌喝咖啡", subject="用户", predicate="态度",
                    object="咖啡", importance=0.85, category="fact",
                )]}),
                json.dumps([{"op": "UPDATE", "target_key": old_id,
                             "new_text": "用户讨厌喝咖啡", "reason": "冲突"}]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        items = {str(i.key): dict(i.value) for i in await _store_items(store, uid)}
        # HITL 门命中（hybrid：importance≥0.8 ∩ category∈{fact,style}）→ 新条
        # pending_review（against=旧条、deadline=7d）；旧条裁决前持续生效
        assert len(items) == 2
        new_value = MemoryItemValue.model_validate(
            [v for k, v in items.items() if k != old_id][0]
        )
        assert new_value.validity == "pending_review"
        assert new_value.review is not None
        assert str(new_value.review.against) == old_id
        assert MemoryItemValue.model_validate(items[old_id]).validity == "current"
        events = [e for e in await _load_events() if e.actor == "pipeline"]
        assert [e.op for e in events] == ["review"]
        assert events[0].actor == "pipeline"

    async def test_noop_no_store_write_no_audit(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        model = _make_model(
            [
                json.dumps({"candidates": [_candidate()]}),
                json.dumps([{"op": "NOOP", "target_key": None, "new_text": None,
                             "reason": "重复信息"}]),
            ]
        )
        await _service(store, model=model).run_job(job_id)
        assert await _store_items(store, uid) == []
        assert [e for e in await _load_events() if e.actor == "pipeline"] == []
        job = await _load_job(job_id)
        assert job.applied == []  # NOOP 不进 applied 摘要（无动作）

    async def test_profile_update_runs_only_when_enabled_and_passes_pii(
        self, pipeline_runtime
    ) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        spec = {
            **_DEFAULT_SPEC,
            "memory": {**_DEFAULT_SPEC["memory"]},
        }
        model = _make_model(
            [
                json.dumps({"candidates": [_candidate()]}),
                json.dumps([{"op": "ADD", "target_key": None, "new_text": None,
                             "reason": "稳定事实"}]),
                "## 用户画像\n\n主力技术栈 Vue3 与 FastAPI。",
            ]
        )
        # profile_enabled=false（缺省）→ 第 ③ 次 LLM 调用不发生
        await _service(store, spec=spec, model=model).run_job(job_id)
        assert len(model.prompts) == 2
        # 翻开 profile_enabled → 第三次调用发生 + profile 文档写入
        thread2, turns2 = await _seed_thread_turns([{"query": "q2"}])
        job2 = await _seed_job(thread2.id, [turns2[0].id])
        factory = get_session_factory()
        async with factory() as session:
            from app.db.models import UserMemorySettings

            row = await session.get(UserMemorySettings, uuid.UUID(uid))
            if row is None:
                row = UserMemorySettings(user_id=uuid.UUID(uid), profile_enabled=True)
                session.add(row)
            else:
                row.profile_enabled = True
            await session.commit()
        try:
            model2 = _make_model(
                [
                    json.dumps({"candidates": [_candidate()]}),
                    json.dumps([{"op": "ADD", "target_key": None, "new_text": None,
                                 "reason": "稳定事实"}]),
                    "## 用户画像\n\n主力技术栈 Vue3 与 FastAPI。",
                ]
            )
            await _service(store, spec=spec, model=model2).run_job(job2)
            assert len(model2.prompts) == 3
            assert model2.run_names[2] == "memory.profile_update"
            profile = await store.aget(("users", uid, "profile"), "main")
            assert profile is not None
            assert "Vue3" in dict(profile.value)["markdown"]
        finally:
            factory = get_session_factory()
        async with factory() as session:
                from app.db.models import UserMemorySettings

                row = await session.get(UserMemorySettings, uuid.UUID(uid))
                row.profile_enabled = False
                await session.commit()

    async def test_profile_pii_hit_keeps_old_version(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        factory = get_session_factory()
        async with factory() as session:
            from app.db.models import UserMemorySettings

            row = await session.get(UserMemorySettings, uuid.UUID(uid))
            if row is None:
                row = UserMemorySettings(user_id=uuid.UUID(uid), profile_enabled=True)
                session.add(row)
            else:
                row.profile_enabled = True
            await session.commit()
        old_markdown = "## 旧画像\n\n干净内容。"
        await store.aput(("users", uid, "profile"), "main",
                         {"kind": "profile", "markdown": old_markdown,
                          "updated_at": datetime.now(UTC).isoformat()})
        try:
            thread, turns = await _seed_thread_turns([{"query": "q"}])
            job_id = await _seed_job(thread.id, [turns[0].id])
            model = _make_model(
                [
                    json.dumps({"candidates": [_candidate()]}),
                    # ADD 决策=applied 非空 → profile_update 步真跑（空决策时该步早退，
                    # 门不经过——本用例须真正抵达 profile PII 门）
                    json.dumps([{"op": "ADD", "target_key": None, "new_text": None,
                                 "reason": "稳定事实"}]),
                    "画像含手机号 13712345678 请回电。",
                ]
            )
            await _service(store, model=model).run_job(job_id)
            profile = await store.aget(("users", uid, "profile"), "main")
            assert dict(profile.value)["markdown"] == old_markdown  # 整版不写入保留旧版
        finally:
            async with factory() as session:
                from app.db.models import UserMemorySettings

                row = await session.get(UserMemorySettings, uuid.UUID(uid))
                if row is not None:
                    row.profile_enabled = False
                    await session.commit()

    async def test_profile_pii_beyond_500_keeps_old_version(self, pipeline_runtime) -> None:
        """评审 f22 端到端锁死（扫描窗盲区）：profile 产出 PII 位于 >500 位置——
        修复前缺省窗（500）扫不到 → 盲区落库→每轮注入画像段→导出全文；修复后
        扫描窗=PROFILE_MARKDOWN_MAX_CHARS 全量域，整版不写入保留旧版。"""
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        factory = get_session_factory()
        async with factory() as session:
            from app.db.models import UserMemorySettings

            row = await session.get(UserMemorySettings, uuid.UUID(uid))
            if row is None:
                row = UserMemorySettings(user_id=uuid.UUID(uid), profile_enabled=True)
                session.add(row)
            else:
                row.profile_enabled = True
            await session.commit()
        old_markdown = "## 旧画像\n\n干净内容。"
        await store.aput(("users", uid, "profile"), "main",
                         {"kind": "profile", "markdown": old_markdown,
                          "updated_at": datetime.now(UTC).isoformat()})
        try:
            thread, turns = await _seed_thread_turns([{"query": "q"}])
            job_id = await _seed_job(thread.id, [turns[0].id])
            # PII 在位置 ~600（>500 缺省窗外、<2000 profile 域内）；ADD 决策=profile
            # 步真跑（空决策早退不经过门）
            model = _make_model(
                [
                    json.dumps({"candidates": [_candidate()]}),
                    json.dumps([{"op": "ADD", "target_key": None, "new_text": None,
                                 "reason": "稳定事实"}]),
                    "x" * 600 + "手机号 13712345678 请回电。",
                ]
            )
            await _service(store, model=model).run_job(job_id)
            profile = await store.aget(("users", uid, "profile"), "main")
            assert dict(profile.value)["markdown"] == old_markdown  # 整版不写入保留旧版
        finally:
            async with factory() as session:
                from app.db.models import UserMemorySettings

                row = await session.get(UserMemorySettings, uuid.UUID(uid))
                if row is not None:
                    row.profile_enabled = False
                    await session.commit()

    async def test_profile_output_capped_at_2000(self, pipeline_runtime) -> None:
        """评审 f22：管道 profile 产出加长度帽 ≤2000 对齐 REST 面（修复前无帽直落库）；
        落库终形=扫描窗=帽三者一致，杜绝「写面长度域 > 扫描窗」组合再现。"""
        store = pipeline_runtime.store
        uid = common_settings.default_user_id
        factory = get_session_factory()
        async with factory() as session:
            from app.db.models import UserMemorySettings

            row = await session.get(UserMemorySettings, uuid.UUID(uid))
            if row is None:
                row = UserMemorySettings(user_id=uuid.UUID(uid), profile_enabled=True)
                session.add(row)
            else:
                row.profile_enabled = True
            await session.commit()
        try:
            thread, turns = await _seed_thread_turns([{"query": "q"}])
            job_id = await _seed_job(thread.id, [turns[0].id])
            model = _make_model(
                [
                    json.dumps({"candidates": [_candidate()]}),
                    json.dumps([{"op": "ADD", "target_key": None, "new_text": None,
                                 "reason": "稳定事实"}]),
                    "## 画像\n\n" + "好" * 2600,  # 干净长产出（>2000 帽）
                ]
            )
            await _service(store, model=model).run_job(job_id)
            profile = await store.aget(("users", uid, "profile"), "main")
            markdown = dict(profile.value)["markdown"]
            assert len(markdown) == 2000  # 帽后落库（REST 面 MemoryProfileUpdateRequest 同域）
            assert markdown.startswith("## 画像")
        finally:
            async with factory() as session:
                from app.db.models import UserMemorySettings

                row = await session.get(UserMemorySettings, uuid.UUID(uid))
                if row is not None:
                    row.profile_enabled = False
                    await session.commit()

    async def test_llm_failure_marks_failed_with_error(self, pipeline_runtime) -> None:
        class _Boom(_FakeModel):
            async def ainvoke(self, prompt_text, config=None):
                raise RuntimeError("gateway down")

        store = pipeline_runtime.store
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [turns[0].id])
        await _service(store, model=_Boom([])).run_job(job_id)
        job = await _load_job(job_id)
        assert job.status == "failed"
        assert job.finished_at is not None
        assert job.error and job.error["code"] == "500001"
        assert "gateway" not in str(job.error)  # 零内部细节泄漏（message 只带类型面）

    async def test_incognito_input_physically_filtered_at_execution(
        self, pipeline_runtime
    ) -> None:
        """无痕输入物理过滤（执行时点二次防线——job 行被篡改含无痕轮也拦）。"""
        store = pipeline_runtime.store
        thread, turns = await _seed_thread_turns(
            [{"query": "无痕问题", "incognito": True}]
        )
        job_id = await _seed_job(thread.id, [turns[0].id])  # 篡改形态：无痕轮在列
        model = _make_model([json.dumps({"candidates": [_candidate()]})])
        await _service(store, model=model).run_job(job_id)
        job = await _load_job(job_id)
        assert job.status == "skipped"
        assert model.prompts == []  # 零 LLM 调用

    async def test_empty_input_marks_skipped(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        job_id = await _seed_job(thread.id, [])
        model = _make_model([])
        await _service(store, model=model).run_job(job_id)
        job = await _load_job(job_id)
        assert job.status == "skipped"
        assert job.finished_at is not None
        assert model.prompts == []


# ---- trigger A idle + startup_recover ----


class TestTriggerIdle:
    async def test_increment_filters_incognito_and_rolled_back(
        self, pipeline_runtime
    ) -> None:
        store = pipeline_runtime.store
        thread, turns = await _seed_thread_turns([
            {"query": "正常轮"},
            {"query": "无痕轮", "incognito": True},
            {"query": "回滚轮", "cancel_reason": "rolled_back", "status": "canceled",
             "answer_md": None},
        ])
        svc = _service(store)
        job_id = await svc.spawn_idle_job(str(thread.id))
        assert job_id is not None
        job = await _load_job(job_id)
        # 输入仅含非无痕且非 rolled_back 轮（物理过滤）
        assert job.input_turn_ids == [str(turns[0].id)]
        assert job.trigger_type == "thread_idle"
        assert job.status == "pending"

    async def test_all_incognito_increment_creates_skipped_job(
        self, pipeline_runtime
    ) -> None:
        store = pipeline_runtime.store
        thread, turns = await _seed_thread_turns([
            {"query": "无痕一", "incognito": True},
            {"query": "无痕二", "incognito": True},
        ])
        svc = _service(store)
        job_id = await svc.spawn_idle_job(str(thread.id))
        assert job_id is None  # skipped 任务不入队
        rows = (await _all_jobs())
        assert len(rows) == 1
        assert rows[0].status == "skipped"
        assert rows[0].input_turn_ids == []  # input_turn_ids 仅含非无痕轮

    async def test_empty_increment_no_job(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        svc = _service(store)
        first = await svc.spawn_idle_job(str(thread.id))
        assert first is not None
        job = await _load_job(first)
        job.status = "completed"
        factory = get_session_factory()
        async with factory() as session:
            row = await session.get(MemoryExtractionJob, job.id)
            row.status = "completed"
            row.input_turn_ids = [str(turns[0].id)]
            await session.commit()
        # 增量已全部被消费 → 不再建任务
        assert await svc.spawn_idle_job(str(thread.id)) is None

    async def test_active_job_mutex(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        await _seed_job(thread.id, [turns[0].id])  # pending 活动任务在位
        svc = _service(store)
        assert await svc.spawn_idle_job(str(thread.id)) is None

    async def test_running_turn_mutex(self, pipeline_runtime) -> None:
        store = pipeline_runtime.store
        thread, turns = await _seed_thread_turns([
            {"query": "q", "status": "running"},
        ])
        svc = _service(store)
        assert await svc.spawn_idle_job(str(thread.id)) is None


class TestStartupRecover:
    async def test_running_reset_to_pending_and_both_enqueued(
        self, pipeline_runtime
    ) -> None:
        store = pipeline_runtime.store
        thread, turns = await _seed_thread_turns([{"query": "q"}])
        thread2, turns2 = await _seed_thread_turns([{"query": "q2"}])
        pending_id = await _seed_job(thread.id, [turns[0].id], trigger="thread_idle")
        # 每线程至多一个活动任务（uq_mem_jobs_thread_active）——running 行落第二线程
        running_id = await _seed_job(thread2.id, [], trigger="thread_idle", status="running")
        from app.services.memory_extraction_service import ExtractionRuntime

        enqueued: list[str] = []
        runtime = ExtractionRuntime(
            session_factory=get_session_factory(),
            store_provider=lambda: store,
            enqueue_hook=enqueued.append,
        )
        recovered = await runtime.startup_recover()
        assert recovered == 2
        assert sorted(enqueued) == sorted([pending_id, running_id])
        row = await _load_job(running_id)
        assert row.status == "pending"  # running 复位（worker 死亡→重跑整链）
        assert row.started_at is None


# ---- 辅助 ----


async def _seed_manual_item(store, uid: str, text: str, category: str = "fact") -> str:
    """种既有 store 条目（save_manual 全门真链——返回 memory_id）。"""
    from app.services.memory_service import MemoryService

    factory = get_session_factory()
    async with factory() as session:
        svc = MemoryService(session, store)
        outcome = await svc.save_manual(user_id=uid, text=text, category=category)
        assert outcome.status == "saved", outcome
        await session.commit()
        return outcome.memory_id  # type: ignore[return-value]


def new_key_of(items: dict, old_key: str) -> str:
    return [k for k in items if k != old_key][0]


async def _all_jobs() -> list[MemoryExtractionJob]:
    factory = get_session_factory()
    async with factory() as session:
        return (await session.scalars(select(MemoryExtractionJob))).all()
