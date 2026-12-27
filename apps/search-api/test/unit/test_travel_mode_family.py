"""unit 层：travel 批次 2 第一段——mode 扩容族（helper 收敛 + 默认值字典 + DTO 枚举 + 灰度闸 + thread 聚合）。

契约锚点（批次 2 简报雷区/接入面清单 + api.md v1.67 §2.1 / nacos-config.md v1.79 §3）：
- mode 三值 fast|deep|travel（api.md §2.1 v1.66）——`app/agent/mode.py` 判定 helper
  单点收敛「mode∈{fast,deep} 二值世界」假设；travel 不再被 `!= "deep"` 误吞；
- 按 mode 默认值字典四处（guards LLM/tool 超时、llm thinking 档位、turn_service
  轮级硬超时）加 travel 行；
- DTO 枚举：SearchMode 三值（schemas/common.py）；StageKey 8→11 值（+intake|
  orchestrate|conflict——api.md §7.2 v1.66，对齐 frontend api.d.ts StageKey 镜像）；
- 灰度总闸：spec.travel.enabled 缺省 false——关闸期 mode=travel 建轮一律 400001
  （api.md §2.1/§0 v1.66；G3：关闸期零 travel 轮存在=存量行为逐字节）；
- thread mode_summary：travel 轮归 mixed（api.md 契约未钉 travel 单独聚合值——
  travel 单独值 or 沿 mixed 归用户裁决；本批锁定现状行为防漂移）；
- decision 分歧采样 fast-only / followups fast-only / artifact 导出 deep 门：
  travel 显式排除（travel 的 artifact_type=trip 不进 deep 导出门禁语义——批次 4/5
  trip 导出实装另批）。
"""

from typing import Any, get_args

import pytest
from sqlalchemy.sql.selectable import Select

from app.agent import mode as mode_rules
from app.agent.guards import _DEFAULT_LLM_TIMEOUT_S, _DEFAULT_TOOL_TIMEOUT_S
from app.agent.llm import _DEFAULT_THINKING, _MODE_THINKING_VALUES, resolve_thinking
from app.db.models import Thread
from app.exception import BadRequestException
from app.schemas.common import SearchMode
from app.schemas.turn import StageKey
from app.schemas.thread import ThreadCreate
from app.services import thread_service as thread_service_module
from app.services.artifact_service import _export_gate
from app.services.decision_divergence import build_sample
from app.services.followups_service import FollowupsSettings, should_generate_followups
from app.services.thread_service import ThreadService, _summary_mode

USER_ID = "00000000-0000-4000-8000-000000000001"
THREAD_ID = "7d2f0a1e-0000-4000-8000-000000000002"


# ---- ① 判定 helper（app/agent/mode.py 单点收敛） ----


class TestModeHelpers:
    def test_is_fast_mode_exact_match(self) -> None:
        assert mode_rules.is_fast_mode("fast") is True
        assert mode_rules.is_fast_mode("deep") is False
        assert mode_rules.is_fast_mode("travel") is False

    def test_is_fast_mode_not_swallowed_by_deep_negation(self) -> None:
        """回归锚：travel 不再命中 `!= "deep"` 形态（resume 误吞雷区）。"""
        assert mode_rules.is_fast_mode("travel") is False

    def test_is_deep_mode_exact_match(self) -> None:
        assert mode_rules.is_deep_mode("deep") is True
        assert mode_rules.is_deep_mode("fast") is False
        assert mode_rules.is_deep_mode("travel") is False

    def test_is_travel_mode_exact_match(self) -> None:
        assert mode_rules.is_travel_mode("travel") is True
        assert mode_rules.is_travel_mode("fast") is False
        assert mode_rules.is_travel_mode("deep") is False

    def test_helpers_none_and_unknown_fallback(self) -> None:
        assert mode_rules.is_fast_mode(None) is False
        assert mode_rules.is_deep_mode(None) is False
        assert mode_rules.is_travel_mode(None) is False
        assert mode_rules.is_fast_mode("") is False

    def test_first_stage_key_mapping(self) -> None:
        """图前首 stage 分叉（turn_service 图前发布 + safety_check pre_route 拒答帧同源）：
        fast=rewrite / deep=plan / travel=intake（api.md §7.4 travel 序列首段）。"""
        assert mode_rules.first_stage_key_for_mode("fast") == "rewrite"
        assert mode_rules.first_stage_key_for_mode("deep") == "plan"
        assert mode_rules.first_stage_key_for_mode("travel") == "intake"

    def test_first_stage_key_unknown_falls_back_rewrite(self) -> None:
        """mode 未知回落 rewrite（与既有 `!= "deep"` 形态对未知值的行为逐字节一致）。"""
        assert mode_rules.first_stage_key_for_mode("") == "rewrite"
        assert mode_rules.first_stage_key_for_mode(None) == "rewrite"
        assert mode_rules.first_stage_key_for_mode("ultra") == "rewrite"

    def test_travel_enabled_from_spec(self) -> None:
        """灰度总闸纯判定：节缺失=关闭（缺省 false 契约）；严格 true 才开。"""
        assert mode_rules.travel_enabled_from_spec({}) is False
        assert mode_rules.travel_enabled_from_spec(None) is False
        assert mode_rules.travel_enabled_from_spec({"travel": {}}) is False
        assert mode_rules.travel_enabled_from_spec({"travel": {"enabled": False}}) is False
        assert mode_rules.travel_enabled_from_spec({"travel": {"enabled": True}}) is True
        assert mode_rules.travel_enabled_from_spec({"travel": "junk"}) is False
        assert mode_rules.travel_enabled_from_spec({"travel": {"enabled": "true"}}) is False


# ---- ② 按 mode 默认值字典四处加 travel 行 ----


class TestModeDefaultDicts:
    def test_guards_llm_timeout_travel_row(self) -> None:
        assert _DEFAULT_LLM_TIMEOUT_S["travel"] == 120.0  # 镜像 deep（批次 3/4 探针后调）

    def test_guards_tool_timeout_travel_row(self) -> None:
        assert _DEFAULT_TOOL_TIMEOUT_S["travel"] == 30.0  # 镜像 deep

    def test_llm_thinking_travel_row(self) -> None:
        assert _DEFAULT_THINKING["travel"] == "on"  # 镜像 deep（travel 节点门控扩面归实施批探针）
        assert "low" not in _MODE_THINKING_VALUES["travel"]
        assert set(_MODE_THINKING_VALUES["travel"]) == {"on", "off"}

    def test_resolve_thinking_travel(self) -> None:
        spec: dict[str, Any] = {"travel": {"thinking": "off"}}
        assert resolve_thinking(spec, "travel") == "off"
        assert resolve_thinking({"travel": {"thinking": "low"}}, "travel") == "on"  # 越界回落
        assert resolve_thinking({}, "travel") == "on"  # 键缺失回落缺省

    def test_turn_timeout_travel_row_600(self) -> None:
        """契约钉死 travel.turn_timeout_s=600（nacos-config.md §3 v1.77）。"""
        from app.services.turn_service import _DEFAULT_TURN_TIMEOUT_S

        assert _DEFAULT_TURN_TIMEOUT_S["travel"] == 600.0

    def test_turn_timeout_fallback_travel(self) -> None:
        """_turn_timeout_s：spec.travel 节缺失回落 600（mode 未知仍回落 fast=现状）。"""
        from app.services.turn_service import ThreadScheduler

        assert ThreadScheduler._turn_timeout_s(None, {"travel": {}}, "travel") == 600.0
        assert ThreadScheduler._turn_timeout_s(None, {"travel": {"turn_timeout_s": 300}}, "travel") == 300.0
        assert ThreadScheduler._turn_timeout_s(None, {}, "fast") == 120.0  # G3：fast 现状


# ---- ③ DTO 枚举（api 边界） ----


class TestDtoEnums:
    def test_search_mode_three_values(self) -> None:
        assert set(get_args(SearchMode)) == {"fast", "deep", "travel"}

    def test_thread_create_accepts_travel_mode(self) -> None:
        payload = ThreadCreate(query="帮我规划五一杭州三日游", mode="travel")  # type: ignore[arg-type]
        assert payload.mode == "travel"

    def test_thread_create_rejects_unknown_mode(self) -> None:
        with pytest.raises(Exception):
            ThreadCreate(query="x", mode="ultra")  # type: ignore[arg-type]

    def test_stage_key_eleven_values(self) -> None:
        """api.md §7.2 v1.66：8 值 + intake|orchestrate|conflict（travel_writer 复用
        write）——对齐 frontend api.d.ts StageKey 十一值镜像，消除批次 1 临时漂移。"""
        assert set(get_args(StageKey)) == {
            "rewrite",
            "search",
            "read",
            "reflect",
            "plan",
            "write",
            "code_exec",
            "file_gen",
            "intake",
            "orchestrate",
            "conflict",
        }


# ---- ④ thread 聚合（SummaryMode 族） ----


class TestThreadSummaryMode:
    def test_travel_only_thread_is_mixed(self) -> None:
        """travel 轮入聚合落 mixed（现状行为锁定——travel 单独聚合值归用户裁决）。"""
        assert _summary_mode({"travel"}) == "mixed"

    def test_travel_mixed_with_fast_or_deep(self) -> None:
        assert _summary_mode({"fast", "travel"}) == "mixed"
        assert _summary_mode({"deep", "travel"}) == "mixed"

    def test_fast_and_deep_unchanged(self) -> None:
        """G3：fast/deep 聚合现状逐字节。"""
        assert _summary_mode({"fast"}) == "fast"
        assert _summary_mode({"deep"}) == "deep"
        assert _summary_mode({"fast", "deep"}) == "mixed"


# ---- ⑤ travel 显式排除面（decision 分歧 / followups / artifact 导出门禁） ----


class TestTravelExclusions:
    def test_decision_divergence_skips_travel(self) -> None:
        """decision 分歧采样 fast-only（decision_divergence.build_sample 跳过规则 2
        显式化——travel 与 deep 同样不产样本）。"""
        sample = build_sample(
            mode="travel",
            turn_status="completed",
            query="q",
            query_lang="zh",
            history=[],
            final_state={},
            shadow_extra={"decision_shadow": {}},
            shadow_collect=True,
            rewrite_pass_count=1,
        )
        assert sample is None

    def test_followups_never_for_travel(self) -> None:
        """followups fast-only 显式化——travel 轮终态零 followups（api.md §7.1 deep 不
        触发先例的 travel 扩展）。"""
        settings = FollowupsSettings(enabled=True, count=5, generate_timeout_ms=8000, sse_hold_window_ms=10000)
        assert (
            should_generate_followups(
                settings=settings,
                mode="travel",
                status="completed",
                answer_md="# 行程",
                file_gen_intent=False,
            )
            is False
        )

    def test_export_gate_travel_not_deep_semantics(self) -> None:
        """travel 的 artifact_type=trip 不进 deep 导出门禁语义（409003 判据现状锁定；
        trip 导出实装归批次 4/5 另批）。"""
        assert _export_gate("travel", "completed", "# 行程") is False
        assert _export_gate("travel", "degraded", "# 行程") is False
        # G3：deep/fast 现状逐字节
        assert _export_gate("deep", "completed", "# 报告") is True
        assert _export_gate("deep", "failed", "# 报告") is False
        assert _export_gate("fast", "completed", "# 答案") is False


# ---- ⑥ 灰度总闸（api.md §2.1 v1.66：关闸期 mode=travel 一律 400001） ----


class _FakeScalars:
    def __init__(self, rows: list[object]) -> None:
        self._rows = list(rows)

    def all(self) -> list[object]:
        return list(self._rows)

    def first(self) -> object | None:
        return self._rows[0] if self._rows else None


class _FakeSession:
    """最小异步会话假体（test_thread_service 形态）：建轮链路只 flush。

    scalars_queue：按调用序出队的**行集列表**（每个元素是一次 scalars() 的回放行集）。
    """

    def __init__(self, scalars_queue: list[list[object]] | None = None) -> None:
        self.added: list[object] = []
        self.flushes = 0
        self.commits = 0
        self.scalars_queue: list[list[object]] = list(scalars_queue or [])

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def add_all(self, objs: Any) -> None:
        self.added.extend(objs)

    async def flush(self) -> None:
        self.flushes += 1

    async def commit(self) -> None:  # pragma: no cover —— 铁律哨兵
        self.commits += 1

    async def scalars(self, statement: Select) -> _FakeScalars:
        return _FakeScalars(self.scalars_queue.pop(0) if self.scalars_queue else [])


def _owned_thread() -> Thread:
    return Thread(
        id=THREAD_ID,
        user_id=USER_ID,
        title="t",
        mode_summary="fast",
        turn_count=1,
    )


@pytest.fixture()
def gate_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(thread_service_module, "_resolve_travel_enabled", lambda: False)


@pytest.fixture()
def gate_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(thread_service_module, "_resolve_travel_enabled", lambda: True)


class TestTravelGrayGate:
    async def test_create_turn_travel_gate_closed_400001(self, gate_closed: None) -> None:
        db = _FakeSession()
        service = ThreadService(db)  # type: ignore[arg-type]
        payload = ThreadCreate(query="五一行程", mode="travel")  # type: ignore[arg-type]
        with pytest.raises(BadRequestException):
            await service.create_turn(
                str(THREAD_ID), payload, user_id=USER_ID, chat_model_key="qwen", model_name="chat-standard"
            )
        assert db.added == []  # 拒绝先于任何写库

    async def test_create_thread_with_turn_travel_gate_closed_400001(self, gate_closed: None) -> None:
        db = _FakeSession()
        service = ThreadService(db)  # type: ignore[arg-type]
        payload = ThreadCreate(query="五一行程", mode="travel")  # type: ignore[arg-type]
        with pytest.raises(BadRequestException):
            await service.create_thread_with_turn(
                payload, user_id=USER_ID, chat_model_key="qwen", model_name="chat-standard"
            )
        assert db.added == []

    async def test_create_turn_travel_gate_open_proceeds(self, gate_open: None) -> None:
        """翻闸后 mode=travel 建轮放行（轮行 mode=travel 落库）——放量面。"""
        db = _FakeSession(scalars_queue=[[_owned_thread()], []])
        service = ThreadService(db)  # type: ignore[arg-type]
        payload = ThreadCreate(query="五一行程", mode="travel")  # type: ignore[arg-type]
        result = await service.create_turn(
            str(THREAD_ID), payload, user_id=USER_ID, chat_model_key="qwen", model_name="chat-standard"
        )
        assert result.status == "pending"
        from app.db.models import Turn as TurnModel

        turns = [obj for obj in db.added if isinstance(obj, TurnModel)]
        assert turns and turns[-1].mode == "travel"

    async def test_fast_deep_unaffected_by_gate(self, gate_closed: None) -> None:
        """G3：关闸期 fast/deep 建轮零行为变化（灰度闸只拦 travel）。"""
        db = _FakeSession(scalars_queue=[[_owned_thread()], []])
        service = ThreadService(db)  # type: ignore[arg-type]
        payload = ThreadCreate(query="正常问题", mode="fast")
        result = await service.create_turn(
            str(THREAD_ID), payload, user_id=USER_ID, chat_model_key="qwen", model_name="chat-standard"
        )
        assert result.status == "pending"
        assert db.commits == 0  # 只 flush 不 commit 铁律

    def test_resolve_travel_enabled_fail_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """快照缺失/读取异常 = 关闭（fail-closed：spec 不可读时 travel 恒拒）。"""

        class _Boom:
            def snapshot(self, data_id: str) -> object | None:
                raise RuntimeError("asset center down")

        monkeypatch.setattr(
            thread_service_module, "get_asset_center", lambda: _Boom()
        )
        assert thread_service_module._resolve_travel_enabled() is False

        class _NoneSnap:
            def snapshot(self, data_id: str) -> object | None:
                return None

        monkeypatch.setattr(
            thread_service_module, "get_asset_center", lambda: _NoneSnap()
        )
        assert thread_service_module._resolve_travel_enabled() is False
