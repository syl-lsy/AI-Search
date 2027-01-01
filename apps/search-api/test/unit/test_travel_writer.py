"""unit 层：travel_writer 真件（钉定书 §八；批次 4 C 路出票件）。

钉住的语义（契约溯源）：
- **形态=LLM 流式**（deep_writer.py 先例：``chain.astream(prompt_text)`` 累积→
  ``answer_md``；token 帧经 messages 流翻译——custom emit_token 废弃形态不用）；
- **提示词**=``travel.writer.system``（占位符集 {trip_plan_json, brief_block,
  conflicts_block, data_sources_block, max_chars} 契约钉死）；输入=TripPlan JSON
  （travel_plan）+ brief 块 + conflicts 标注块 + dataSources 编号表；
- **篇幅口径**：代码硬帽 ``TRAVEL_ANSWER_MAX_CHARS=16000`` 截断（超限 errors 留痕
  ``answer_truncated``，不置 degraded）；
- **引用铁律**：travel 轮零 sources 帧——引用以 ``[n]``↔``TripPlan.dataSources[]``
  内联；writer 产出后机械对账（越界 [n] 剔除 + ``stage(write,done).extra.
  citation_dropped`` 仅 >0 携带——deep finalize 先例）；
- **失败兜底**：writer LLM 失败→确定性 TripPlan 渲染器最小面（dump→markdown 表格
  机械拼装）+ errors 留痕 ``writer_llm_failed``——轮终态不置 failed（降级不空票）；
- **产出三件**：answer_md / trip artifact 登记行（``register_code_artifacts(
  artifact_type="trip")`` 通用透传先例——文件写 ``threads/{tid}/artifacts/trip_
  {YYYYMMDD_HHmm}.json``、路径锚定校验）→ state 键 ``travel_artifacts``（TurnRunner
  旁路捕获→done.artifacts，file_gen 同款惯例）；
- **G3 缝=执行面注入**（与 orchestrate 同口径）：``configurable["search_chain"]``
  非 SearchChain → 批次 2 桩退化（帧/answer 与桩逐字节一致）。

全 mock 零网络（unit 层纪律——假流式模型/假 register 注入；``_Env.patch`` 夹具级
强制 ``sandbox_settings.artifacts_dir`` 指 pytest tmp_path，绝不向真实 data/sandbox
漏写 trip artifact）。
"""

import asyncio
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from app.agent.nodes import travel_writer as writer_module
from app.agent.tools.registry import SearchChain

TURN_ID = "c31b9d74-0000-4000-8000-000000000002"
THREAD_ID = "7d2f0a1e-0000-4000-8000-000000000001"


class _FakeStreamModel:
    """假流式模型：astream 产出脚本化 chunk 序列（记录 prompt/config 供断言）。"""

    def __init__(self, chunks: list[str], fail: Exception | None = None) -> None:
        self.chunks = chunks
        self.fail = fail
        self.prompts: list[str] = []
        self.configs: list[Any] = []

    async def astream(self, prompt_text: str, config: Any = None, **kwargs: Any):
        self.prompts.append(prompt_text)
        self.configs.append(config)
        if self.fail is not None:
            raise self.fail
        for chunk in self.chunks:
            yield AIMessage(content=chunk)


class _FakeRegister:
    def __init__(self, fail: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    async def __call__(self, session_factory: Any, **kwargs: Any) -> list[dict[str, Any]]:
        self.calls.append({"session_factory": session_factory, **kwargs})
        if self.fail is not None:
            raise self.fail
        return [
            {
                "artifact_id": "11111111-1111-4111-8111-111111111111",
                "artifact_type": "trip",
                "filename": str(kwargs.get("artifacts", [None])[0].filename),
                "size_bytes": 123,
                "content_type": "application/json",
            }
        ]


class _Env:
    def __init__(self, chunks: list[str], fail: Exception | None = None) -> None:
        self.model = _FakeStreamModel(chunks, fail=fail)
        self.register = _FakeRegister()
        self.frames: list[tuple[str, str, dict[str, Any] | None]] = []

    def patch(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        monkeypatch.setattr(writer_module, "build_chat_model", lambda alias, **kw: self.model)
        monkeypatch.setattr(writer_module, "register_code_artifacts", self.register)
        # 夹具级强制隔离：trip artifact 一律落 pytest tmp（绝不写真实 data/sandbox）
        monkeypatch.setattr(writer_module.sandbox_settings, "artifacts_dir", str(tmp_path))
        monkeypatch.setattr(
            writer_module,
            "emit_stage",
            lambda key, status, **kw: self.frames.append((key, status, kw.get("extra"))),
        )


def _plan_dump(with_sources: bool = True) -> dict[str, Any]:
    """最小 TripPlan dump（snake——writer 只读投影零校验）。"""
    sources: list[dict[str, Any]] = []
    if with_sources:
        sources = [
            {"ref_no": 1, "url": "https://example.com/a", "title": "来源一", "date": "2026-12-31"},
            {"ref_no": 2, "url": "https://example.com/b", "title": "来源二", "date": "2026-12-31"},
        ]
    return {
        "title": "杭州 行程规划",
        "start_date": "2027-05-01",
        "end_date": "2027-05-03",
        "destination": {
            "name": "杭州",
            "bbox": {
                "sw": {"lng": 120.13, "lat": 30.24},
                "ne": {"lng": 120.15, "lat": 30.25},
            },
        },
        "transport": [
            {
                "leg": "outbound",
                "date": "2027-05-01",
                "from_station": "上海虹桥",
                "to_station": "杭州东",
                "depart_time": "08:00",
                "arrive_time": "09:15",
                "carrier": "中国铁路上海局",
                "trip_no": "G7301",
                "price": {"range": "70-90", "currency": "CNY", "source": "12306", "date": "2026-12-31"},
            }
        ],
        "hotels": [],
        "attractions": [],
        "dining": [],
        "specialties": [],
        "days": [],
        "data_sources": sources,
        "disclosures": [],
        "assumptions": [],
        "reminders": [],
        "safety": [],
        "backups": [],
        "budget": {},
    }


def _state(plan: dict[str, Any] | None, enabled: bool = True) -> dict[str, Any]:
    state: dict[str, Any] = {
        "turn_id": TURN_ID,
        "thread_id": THREAD_ID,
        "user_id": "00000000-0000-4000-8000-000000000001",
        "query": "5月1日到5月3日从上海出发去杭州玩3天",
        "mode": "travel",
        "spec": {"travel": {"enabled": enabled}},
        "query_lang": "zh",
        "travel_brief": {
            "fields": {"destination": {"value": "杭州", "confidence": 1.0}},
            "missing_fields": [],
            "assumptions": [],
        },
        "travel_conflicts": [],
        "answer_md": "",
        "errors": [],
    }
    if plan is not None:
        state["travel_plan"] = plan
    return state


def _real_config(**extra: Any) -> dict[str, Any]:
    configurable: dict[str, Any] = {
        "search_chain": SearchChain(sources=["tavily"], backup=None, degraded=False, detail="tavily"),
        "session_factory": object(),  # 假工厂（register 注入缝只记录不触库）
    }
    configurable.update(extra)
    return {"configurable": configurable}


def _run_node(state: dict[str, Any], config: dict[str, Any] | None) -> dict[str, Any]:
    return asyncio.run(writer_module.travel_writer(state, config))  # type: ignore[arg-type]


# ---- ① 关闸/无执行面退化（G3 承载面）----


class TestStubFallback:
    def test_env_patch_isolates_artifacts_dir(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """夹具卫生：_Env.patch 强制 artifacts_dir 指 tmp（绝不漏写真实 data/sandbox）。"""
        env = _Env(chunks=["x"])
        env.patch(monkeypatch, tmp_path)
        assert writer_module.sandbox_settings.artifacts_dir == str(tmp_path)

    def test_enabled_false_stays_stub(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        env = _Env(chunks=["x"])
        env.patch(monkeypatch, tmp_path)
        update = _run_node(_state(None, enabled=False), _real_config())
        assert env.model.prompts == []  # 零 LLM
        assert "批次 2 桩轮" in update["answer_md"]
        assert [(k, s) for k, s, _ in env.frames] == [("write", "running"), ("write", "done")]

    def test_no_surface_stays_stub(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        env = _Env(chunks=["x"])
        env.patch(monkeypatch, tmp_path)
        update = _run_node(_state(None, enabled=True), None)  # 无执行面
        assert env.model.prompts == []
        assert "批次 2 桩轮" in update["answer_md"]


# ---- ② 真件路：流式/提示词面/引用对账 ----


class TestRealPath:
    def test_streaming_answer_and_prompt_face(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        env = _Env(chunks=["# 杭州 行程\n\n", "正文段落 [1]"])
        env.patch(monkeypatch, tmp_path)
        update = _run_node(_state(_plan_dump()), _real_config())
        assert update["answer_md"] == "# 杭州 行程\n\n正文段落 [1]"
        prompt = env.model.prompts[0]
        assert "杭州 行程规划" in prompt  # trip_plan_json 注入
        assert "16000" in prompt  # max_chars
        assert "{{" not in prompt  # 渲染后零残留占位符
        # 评估声明键（§7.1 writer=answer 面）
        config_meta = env.model.configs[0].get("metadata") or {}
        assert config_meta.get("eval_answer") is True
        assert config_meta.get("eval_mode") == "travel"
        # 登记行旁路捕获源
        assert update["travel_artifacts"] and update["travel_artifacts"][0]["artifact_type"] == "trip"
        assert env.register.calls[0]["turn_id"] == TURN_ID

    def test_citation_out_of_range_dropped(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        """越界 [3] 剔除 + stage(write,done).extra.citation_dropped=1（仅 >0 携带）。"""
        env = _Env(chunks=["结论 [1] 与 [3]"])
        env.patch(monkeypatch, tmp_path)
        update = _run_node(_state(_plan_dump(with_sources=True)), _real_config())
        assert "[3]" not in update["answer_md"]
        assert "[1]" in update["answer_md"]
        done_extra = [extra for key, status, extra in env.frames if key == "write" and status == "done"]
        assert done_extra and done_extra[0] == {"citation_dropped": 1}

    def test_in_range_citation_kept_no_extra(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        env = _Env(chunks=["结论 [1]"])
        env.patch(monkeypatch, tmp_path)
        update = _run_node(_state(_plan_dump()), _real_config())
        assert "[1]" in update["answer_md"]
        done_extra = [extra for key, status, extra in env.frames if key == "write" and status == "done"]
        assert done_extra and done_extra[0] is None  # 仅 >0 携带——零剔除键省

    def test_hard_cap_truncation(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        """篇幅硬帽 16000 截断 + errors answer_truncated（不置 degraded）。"""
        env = _Env(chunks=["长" * 20000])
        env.patch(monkeypatch, tmp_path)
        update = _run_node(_state(_plan_dump()), _real_config())
        assert len(update["answer_md"]) == writer_module.TRAVEL_ANSWER_MAX_CHARS
        assert any(e.get("reason") == "answer_truncated" for e in update["errors"])
        assert update.get("degraded") in (False, None)  # 不置 degraded（非熔断语义）

    def test_llm_failure_fallback_renderer(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        """writer LLM 失败→确定性渲染器最小面 + errors writer_llm_failed（不空票）。"""
        env = _Env(chunks=[], fail=RuntimeError("gateway 502"))
        env.patch(monkeypatch, tmp_path)
        update = _run_node(_state(_plan_dump()), _real_config())
        answer = update["answer_md"]
        assert "杭州" in answer
        assert "G7301" in answer  # 交通卡表格机械拼装
        assert any(e.get("reason") == "writer_llm_failed" for e in update["errors"])

    def test_llm_failure_empty_plan_still_answers(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        """plan 缺席 + LLM 失败 → 兜底说明（不空票不置 failed）。"""
        env = _Env(chunks=[], fail=RuntimeError("down"))
        env.patch(monkeypatch, tmp_path)
        update = _run_node(_state(None), _real_config())
        assert update["answer_md"].strip()
        assert any(e.get("reason") == "writer_llm_failed" for e in update["errors"])

    def test_register_failure_non_blocking(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        """artifact 登记失败→errors 留痕；answer 照常（结果零丢失）。"""
        env = _Env(chunks=["答案"])
        env.register.fail = RuntimeError("db down")
        env.patch(monkeypatch, tmp_path)
        update = _run_node(_state(_plan_dump()), _real_config())
        assert update["answer_md"] == "答案"
        assert any(e.get("reason") == "artifact_register_failed" for e in update["errors"])
        assert update["travel_artifacts"] == []

    def test_artifact_file_written_and_anchored(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
        """trip JSON 文件落盘 threads/{tid}/artifacts/trip_{stamp}.json（路径锚定）。"""
        env = _Env(chunks=["答案"])
        env.patch(monkeypatch, tmp_path)
        update = _run_node(_state(_plan_dump()), _real_config())
        files = list(tmp_path.rglob("trip_*.json"))
        assert len(files) == 1
        assert f"threads/{THREAD_ID}/artifacts" in str(files[0])
        assert update["travel_artifacts"]

    def test_artifact_filename_collision_free_same_second(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """B4-11：同线程同秒两轮 trip artifact 不互相覆写（文件名时间戳到秒 +
        冲突唯一后缀；artifacts 登记两行路径互异）。"""
        from datetime import datetime as _real_datetime

        class _FixedDateTime:
            @classmethod
            def now(cls) -> Any:
                return _real_datetime(2027, 1, 1, 12, 0, 0)

        env = _Env(chunks=["答案"])
        env.patch(monkeypatch, tmp_path)
        monkeypatch.setattr(writer_module, "datetime", _FixedDateTime)
        first = _run_node(_state(_plan_dump()), _real_config())
        second = _run_node(_state(_plan_dump()), _real_config())
        first_name = first["travel_artifacts"][0]["filename"]
        second_name = second["travel_artifacts"][0]["filename"]
        assert first_name != second_name  # 同秒不碰撞
        assert first_name.rsplit("/", 1)[-1] == "trip_20270101_120000.json"
        assert second_name.rsplit("/", 1)[-1] == "trip_20270101_120000_2.json"
        files = sorted(tmp_path.rglob("trip_*.json"))
        assert len(files) == 2
        assert {f.name for f in files} == {"trip_20270101_120000.json", "trip_20270101_120000_2.json"}

    def test_llm_failure_warning_sanitizes_secret_and_controls(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, log_records: list[dict[str, Any]]
    ) -> None:
        """F6：writer LLM 失败 warning 文本先 redact_secret_query 后 sanitize_log_text
        ——URL query 密钥与换行控制符零落日志。"""
        env = _Env(
            chunks=[],
            fail=RuntimeError("gateway fail https://gw.example/sse?key=SECRETKEY123&token=TOK987\nline2"),
        )
        env.patch(monkeypatch, tmp_path)
        _run_node(_state(_plan_dump()), _real_config())
        messages = [
            rec["message"] for rec in log_records if "travel writer LLM 调用失败" in rec["message"]
        ]
        assert messages
        assert "SECRETKEY123" not in messages[0]
        assert "TOK987" not in messages[0]
        assert "key=***" in messages[0]
        assert "\n" not in messages[0]


# ---- ④ 观测投影三 compact 键（钉定书 §7.1——B4-03 评审接线）----


class TestObservationProjection:
    """writer GENERATION metadata 三键含/省口径（B4-03 评审修复面锁死）：
    - ``tools_summary_compact``=recorder 投影（configurable['travel_tool_recorder']
      注入缝——与四专家 Observation middleware 同轮共享单实例；缺席→键省略）；
    - ``trip_plan_compact``=state.travel_plan 投影（缺席/畸形→键省略）；
    - ``intake_brief_compact``=brief 复用同源形态（state.travel_brief 恒在→恒发）；
    - 与 with_eval_metadata 产物叠加（eval_answer/eval_mode 保留——先 eval 后叠加，
      两 helper 均浅拷贝保留既有键）；``mode="travel"`` 根键恒发。"""

    def test_generation_metadata_carries_three_compact_keys(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        from app.agent.travel_middleware import ToolCallRecorder

        env = _Env(chunks=["答案"])
        env.patch(monkeypatch, tmp_path)
        recorder = ToolCallRecorder()
        recorder.record("fliggy_search", '{"command":"searchFlights"}', "ok")
        update = _run_node(_state(_plan_dump()), _real_config(travel_tool_recorder=recorder))
        assert update["answer_md"] == "答案"
        metadata = (env.model.configs[0] or {}).get("metadata") or {}
        assert metadata["mode"] == "travel"
        assert "fliggy_search" in metadata["tools_summary_compact"]  # recorder 投影
        assert "杭州 行程规划" in metadata["trip_plan_compact"]  # plan 投影
        assert "destination" in metadata["intake_brief_compact"]  # brief 同源形态
        assert metadata["eval_answer"] is True  # with_eval_metadata 产物保留（叠加不覆盖）
        assert metadata["eval_mode"] == "travel"

    def test_absent_supplies_omit_keys_mode_still_present(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        env = _Env(chunks=["答案"])
        env.patch(monkeypatch, tmp_path)
        _run_node(_state(None), _real_config())  # 零 recorder + 零 plan
        metadata = (env.model.configs[0] or {}).get("metadata") or {}
        assert metadata["mode"] == "travel"
        assert "tools_summary_compact" not in metadata  # 空 recorder → 键省略不置 null
        assert "trip_plan_compact" not in metadata  # plan 缺席 → 键省略
        assert "intake_brief_compact" in metadata  # brief 恒在
        assert metadata["eval_answer"] is True


# ---- ⑤ 批次 4 收尾评审修复（P2×1 + P3×2）----


class TestReviewFixesWriter:
    def test_model_build_failure_falls_back(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """P2：模型构建失败（别名非法等）→ 兜底渲染 + writer_llm_failed（不穿出）。"""
        env = _Env(chunks=["答案"])
        env.patch(monkeypatch, tmp_path)

        def _boom(alias: str, **kwargs: Any) -> Any:
            raise ValueError("未知模型别名")

        monkeypatch.setattr(writer_module, "build_chat_model", _boom)
        update = _run_node(_state(_plan_dump()), _real_config())
        assert "杭州" in update["answer_md"]
        assert any(e.get("reason") == "writer_llm_failed" for e in update["errors"])

    def test_prompt_render_failure_falls_back(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """P2：提示词渲染失败（键缺失等）→ 兜底渲染 + writer_llm_failed（不穿出）。"""
        env = _Env(chunks=["答案"])
        env.patch(monkeypatch, tmp_path)

        def _boom(*args: Any, **kwargs: Any) -> Any:
            raise KeyError("travel.writer.system")

        monkeypatch.setattr(writer_module, "render_prompt", _boom)
        update = _run_node(_state(_plan_dump()), _real_config())
        assert "杭州" in update["answer_md"]
        assert any(e.get("reason") == "writer_llm_failed" for e in update["errors"])

    def test_empty_thread_id_skips_artifact_disk_write(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """P3-d：thread_id 空 → 不落盘（防 threads//artifacts 双斜杠路径）+ 留痕。"""
        env = _Env(chunks=["答案"])
        env.patch(monkeypatch, tmp_path)
        state = _state(_plan_dump())
        state["thread_id"] = ""
        update = _run_node(state, _real_config())
        assert update["answer_md"] == "答案"
        assert list(tmp_path.rglob("trip_*.json")) == []
        assert any(e.get("reason") == "artifact_register_failed" for e in update["errors"])
        assert update["travel_artifacts"] == []

    def test_artifact_file_write_offloaded_to_thread(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ) -> None:
        """P3-e：同步文件 IO 经 asyncio.to_thread（不阻塞事件循环）。"""
        env = _Env(chunks=["答案"])
        env.patch(monkeypatch, tmp_path)
        calls: list[Any] = []
        real_to_thread = asyncio.to_thread

        async def _spy(func: Any, *args: Any, **kwargs: Any) -> Any:
            calls.append(func)
            return await real_to_thread(func, *args, **kwargs)

        monkeypatch.setattr(writer_module.asyncio, "to_thread", _spy)
        _run_node(_state(_plan_dump()), _real_config())
        assert calls
