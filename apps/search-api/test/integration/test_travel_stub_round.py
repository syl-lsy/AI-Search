"""integration 层：travel 翻闸桩轮全链路（travel 批次 2 缺口 1 补齐——立项
docs/travel-initiation-20261129.md §5 批次 2 交付栏「桩轮 e2e 可跑」的本层承载）。

翻闸臂（真服务真库零 LLM 零真源）：mode=travel 建轮过灰度闸 → ThreadScheduler
真 TurnRunner → route_by_mode travel 行 → 真 travel 子图（intake 真件 + 四桩节点）
→ SSE 事件流（终态后 GET 全量回放）→ turns 终态 completed + answer_md。

零 LLM 判据（integration 纪律）：
- 全链路臂 query 经 L0 确定性抽取全命中六项 tier1（免 L1——travel_intake 直通形态；
  查询构造经 extract_l0 对内置种子规则实证：「2人」直连形态命中 party_size 正则，
  「2个人」不命中——正则只容 位|人|大|成 直连）；
- 非旅游守门臂 L1 假链（include_raw 信封假体——unit test_travel_intake_node 同款形态），
  只为驱动 route_after_intake 条件边真图 END 分支；
- 四桩节点（orchestrate/conflict_check/conflict_resolve/writer）确定性零 LLM 零 MCP。
关闸 400001 反向臂=test_travel_gray_gate.py（不重复）；fast/deep 行为归既有桩流套件。

事件断言面=SSE 回放（§7.1 首连全量重放——turn_events 落库子集的发布侧同源，
终态后通道关闭、GET 读全量回放体，沿 test_sse.py 既有口径；逐帧序列断言取 SSE
而非 §2.5 stages[]——后者是 running/done 配对聚合面，非逐帧）。
事件断言锚（api.md §7.4 v1.66 travel 序列桩轮现行子集；§7.2 stage_key 枚举 v1.68）：
stage(intake,running〔TurnRunner 图前发布〕/done)
→ stage(orchestrate,running)×5〔四域进度帧就地更新：1 起始+4 累计 done〕
→ stage(orchestrate,done) → stage(conflict,running) → stage(conflict,done,extra.fixed=0)
→ stage(write,running,label=装配行程报告) → stage(write,done) → done（TurnRunner 落库后自发布）；
travel 轮零 sources/images（§7.4 :1444 结构性抑制）。
"""

from typing import Any

import pytest

from app.agent.nodes.travel_intake import (
    IntakeParseOutput,
    NON_TRAVEL_GUARD_REPLY,
)
from app.core.config import common_settings
from test.integration.test_sse import parse_sse_frames

pytestmark = pytest.mark.requires_db

_USER_ID = common_settings.default_user_id

#: L0 全命中六项 tier1（origin/destination/travel_dates/duration_days/party_size/
#: budget）的直通查询。
_QUERY_FULL_BRIEF = "从上海出发五一去杭州玩3天，2人预算5000元"
_QUERY_NON_TRAVEL = "帮我写一段周报"

#: orchestrate 桩帧序：四域进度帧=1 起始（全 running）+4 累计 done + 1 done 收口
_ORCHESTRATE_FRAMES = [("orchestrate", "running")] * 5 + [("orchestrate", "done")]

_EVENTS_PATH = "/api/v1/turns/{turn_id}/events"


class _OpenGateSnapshot:
    """只带 .payload 的快照假体（travel_enabled_from_spec 快照消费面只读 payload）。"""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload


class _OpenGateCenter:
    """资产中心假体：spec 快照恒 travel.enabled=true（翻闸缝——仅 thread_service
    建轮灰度闸消费；TurnRunner 侧 spec 读 b2_runtime 真资产中心内置缺省，两处
    回落快照源刻意分立：翻闸只影响闸门判定，轮内 spec=内置缺省即桩轮语义）。"""

    def snapshot(self, data_id: str) -> _OpenGateSnapshot:
        return _OpenGateSnapshot({"travel": {"enabled": True}})


@pytest.fixture
def travel_gate_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """翻闸：thread_service 建轮灰度闸的 get_asset_center 换假体（仅本测，G3 面
    ——不落任何持久态；关闸期行为归 test_travel_gray_gate.py）。"""
    from app.services import thread_service  # noqa: PLC0415 —— fixture 局部导入（同 b2_runtime 口径）

    monkeypatch.setattr(thread_service, "get_asset_center", lambda: _OpenGateCenter())


class _TravelThroughGraph:
    """mode 感知路由：travel→真主图壳（真 travel 子图桩轮）；其余→既有桩流假图
    （conftest autouse 假体把非 deep 全量导向 fast 脚本假图——travel 须再包一层
    才能走真子图；fallback 形态与 autouse 逐字节同构，fast/deep 臂零扰动）。"""

    def __init__(self, real_graph: Any, fallback: Any) -> None:
        self._real = real_graph
        self._fallback = fallback

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None,
                subgraphs: bool = False) -> Any:
        if isinstance(payload, dict) and payload.get("mode") == "travel":
            return self._real.astream(payload, config=config, stream_mode=stream_mode,
                                      subgraphs=subgraphs)
        return self._fallback.astream(payload, config=config, stream_mode=stream_mode,
                                      subgraphs=subgraphs)


@pytest.fixture
def travel_real_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    """真 travel 子图接线：turn_service.main_graph 缝换 mode 感知路由（travel 臂走
    真主图壳→真 travel 子图；后装配先于 autouse 假体生效——pytest teardown 逆序
    还原，两 MonkeyPatch 实例互不干扰）。"""
    from app.agent.graphs.main import graph as real_main_graph  # noqa: PLC0415
    from test.integration import stub_flow  # noqa: PLC0415

    monkeypatch.setattr(
        "app.services.turn_service.main_graph",
        _TravelThroughGraph(real_main_graph, stub_flow.ModeRoutingFakeGraph(real_main_graph)),
    )


def _sse_frames(body: str) -> list[tuple[str, dict[str, Any]]]:
    """SSE 回放体 → [(event_type, payload)]（复用 test_sse.parse_sse_frames 三行式解析）。"""
    frames, _heartbeats = parse_sse_frames(body)
    return [(str(f["event"]), f["data"]) for f in frames]


def _stage_frames(events: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, str]]:
    return [
        (str(p["stage_key"]), str(p["status"]))
        for t, p in events
        if t == "stage"
    ]


@pytest.mark.usefixtures("travel_gate_open", "travel_real_graph", "b2_runtime")
class TestTravelStubRoundFullChain:
    async def test_l0_full_brief_stub_round_completed(
        self, async_client: Any, b2_rest: Any
    ) -> None:
        """翻闸全链路：建轮→路由→真子图桩轮→§7.4 travel 桩轮事件序列→completed
        落库（answer_md=确定性占位报告；零 sources/images——来源 TripPlan 通道批次 4）。"""
        response = await async_client.post(
            "/api/v1/threads",
            json={"query": _QUERY_FULL_BRIEF, "mode": "travel"},
            headers={"X-User-Id": _USER_ID},
        )
        assert response.status_code == 200
        assert response.json()["code"] == "0"
        turn_id = response.json()["data"]["turn_id"]

        detail = await b2_rest.wait_turn_status(turn_id, {"completed"})
        # 终态落库面：桩轮占位报告 + travel 导出门禁显式排除（_export_gate 非 deep False）
        assert "行程规划（批次 2 桩轮）" in str(detail.get("answer_md") or "")
        assert "不可用作决策依据" in str(detail.get("answer_md") or "")
        assert detail.get("export_available") is False
        assert detail.get("sources") == []

        events = _sse_frames(
            (await async_client.get(_EVENTS_PATH.format(turn_id=turn_id))).text
        )
        assert _stage_frames(events) == [
            ("intake", "running"),
            ("intake", "done"),
            *_ORCHESTRATE_FRAMES,
            ("conflict", "running"),
            ("conflict", "done"),
            ("write", "running"),
            ("write", "done"),
        ]
        # 四域进度帧就地更新：末个 orchestrate running 帧 subagents 四域全 done
        orchestrate_running = [
            p for t, p in events
            if t == "stage" and p.get("stage_key") == "orchestrate" and p.get("status") == "running"
        ]
        assert orchestrate_running[-1]["extra"]["subagents"] == [
            {"subtopic": domain, "status": "done"}
            for domain in ("transport", "hotel", "attraction", "dining")
        ]
        # conflict done extra.fixed=0（§7.4 冻结例发射形态——镜像随 StageExtra.fixed）
        conflict_done = next(
            p for t, p in events
            if t == "stage" and p.get("stage_key") == "conflict" and p.get("status") == "done"
        )
        assert conflict_done["extra"] == {"fixed": 0}
        # write running label=装配行程报告（travel_writer 复用 write、label 区分——v1.66）
        write_running = next(
            p for t, p in events
            if t == "stage" and p.get("stage_key") == "write" and p.get("status") == "running"
        )
        assert write_running.get("label") == "装配行程报告"
        # travel 轮零 sources/images（api.md §7.4 :1444 结构性抑制）
        assert not [t for t, _ in events if t in ("sources", "images")]
        # done 由 TurnRunner 落库终态后自发布（图不发 done——图内发射面止于 write done）
        assert [t for t, _ in events if t == "done"] == ["done"]

    async def test_non_travel_guard_direct_end(
        self,
        async_client: Any,
        b2_rest: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """non_travel 守门直达 END（PRD A67 末条真图分支）：L1 假链判 non_travel →
        守门文案经 answer_md 走 completed；orchestrate/conflict/write 结构性不出现
        （route_after_intake 条件边——travel 子图唯一 LLM 消费点以假体承载）。"""
        envelope = {
            "raw": None,
            "parsed": IntakeParseOutput(intent="non_travel"),
            "parsing_error": None,
        }

        class _FakeChain:
            async def ainvoke(self, prompt: str, config: Any = None) -> Any:
                return envelope

        class _FakeModel:
            def with_structured_output(self, schema: type, **_: Any) -> _FakeChain:
                return _FakeChain()

        monkeypatch.setattr(
            "app.agent.nodes.travel_intake.build_light_model", lambda *_: _FakeModel()
        )

        response = await async_client.post(
            "/api/v1/threads",
            json={"query": _QUERY_NON_TRAVEL, "mode": "travel"},
            headers={"X-User-Id": _USER_ID},
        )
        assert response.status_code == 200
        turn_id = response.json()["data"]["turn_id"]

        detail = await b2_rest.wait_turn_status(turn_id, {"completed"})
        assert detail.get("answer_md") == NON_TRAVEL_GUARD_REPLY

        assert _stage_frames(_sse_frames(
            (await async_client.get(_EVENTS_PATH.format(turn_id=turn_id))).text
        )) == [
            ("intake", "running"),
            ("intake", "done"),
        ]
