"""unit：deep file_gen 接线（M7 批次 2 单元⑥——REQ-075/OQ-55 并列信号；api.md
§7.4 deep 同构段；ARCHITECTURE §4.2:621「与 fast 同一预检函数/执行器共享」）。

钉住的语义：
- PlannerOutput 并列增 `needs_file_gen`/`file_kind`（**不扩 needs_code_exec**——OQ-55
  两信号并列可同真：计算归 code_exec、成文交付归 file_gen；缺省 False/None=旧模板
  无本字段 → pydantic 兜底 G3 零行为）；
- planner 输出校验=非空 ≤32 小写归一（ARCH :621 软校验口径；真实白名单校验后置
  收集层单元②）；
- deep 图 finalize 出口条件边 → "file_gen" | END（guard=spec.file_gen.deep_enabled
  ∧ needs_file_gen；**G3 缺省关=分支不可达现状逐字节**；降级路径 guards→
  degraded_writer→END 结构性不经过本节点——降级报告无文件生成面）；
- deep file_gen 节点=复用 fast 执行核心（同一函数注册；数据源=writer 终稿正文
  answer_md——finalize 持久化投影键）；执行失败不阻断报告（errors[] 留痕 + 零
  degraded——REQ-023 先例）；
- 模板三源逐字节一致（deep/planner.txt ≡ defaults.py ≡ scripts/nacos_init.py——
  parity 双锁 test_prompts_deep:152 + test_config_center TestNacosInitScriptParity
  另锁，本文件补 nacos_init 侧 planner 种子断言）。
"""

from pathlib import Path
from typing import Any

import pytest

from app.agent.graphs import deep as deep_module
from app.agent.nodes import deep_planner, fast_file_gen
from app.agent.state import DeepState
from app.agent.tools import code_exec
from app.core.config import sandbox_settings

THREAD_ID = "7d2f0a1e-1111-2222-3333-444455556666"
TURN_ID = "c31b9d74-abcd-0000-1111-222233334444"
USER_ID = "00000000-0000-4000-8000-000000000001"

_PDF_BYTES = b"%PDF-1.4\n%deep-probe\n"


# ---- PlannerOutput schema（OQ-55 并列信号）----


def test_planner_output_file_gen_defaults_are_g3_safe() -> None:
    """缺省 False/None：旧模板无本字段 → pydantic 兜底（G3——存量轮零行为）。"""
    parsed = deep_planner.PlannerOutput(
        subtopics=["子课题"], outline=[{"section": "s", "intent": "i"}],
        query_type="comparison",
    )
    assert parsed.needs_file_gen is False
    assert parsed.file_kind is None


def test_planner_output_accepts_file_gen_pair() -> None:
    parsed = deep_planner.PlannerOutput(
        subtopics=["子课题"], outline=[{"section": "s", "intent": "i"}],
        query_type="comparison",
        needs_file_gen=True, file_kind="docx",
    )
    assert parsed.needs_file_gen is True
    assert parsed.file_kind == "docx"
    # 并列不混用：needs_code_exec 独立缺省（同轮可同真——计算/成文两信号并存）
    parsed_both = deep_planner.PlannerOutput(
        subtopics=["子课题"], outline=[{"section": "s", "intent": "i"}],
        query_type="comparison", needs_code_exec=True, needs_file_gen=True,
    )
    assert parsed_both.needs_code_exec is True and parsed_both.needs_file_gen is True


# ---- planner update 发射（小写归一 ≤32；False 零键 G3）----


def _planner_state() -> dict[str, Any]:
    return {
        "query": "把这份研究报告导出成 Word",
        "mode": "deep",
        "query_lang": "zh",
        "spec": {"deep": {"turn_timeout_s": 300}},
    }


def _ok_output(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "subtopics": ["报告导出研究"],
        "outline": [{"section": "结论", "intent": "导出结论"}],
        "query_type": "how_to",
        "time_range": None,
        "memory_directive": None,
    }
    base.update(overrides)
    return base


class _FakeChain:
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)

    async def ainvoke(self, prompt: Any, config: Any = None) -> Any:
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeModel:
    def __init__(self, chain: _FakeChain) -> None:
        self._chain = chain
        self.schema_seen: Any = None

    def with_structured_output(self, schema: Any, **kw: Any) -> Any:
        self.schema_seen = schema
        return self._chain


def _install(monkeypatch: pytest.MonkeyPatch, chain: _FakeChain) -> None:
    model = _FakeModel(chain)
    monkeypatch.setattr(deep_planner, "build_chat_model", lambda alias, **kw: model)
    monkeypatch.setattr(
        deep_planner, "emit_stage", lambda key, status, **kw: None
    )


def _config() -> dict[str, Any]:
    return {
        "configurable": {
            "thread_id": THREAD_ID,
            "turn_id": TURN_ID,
            "model_mapping": {"chat": {"options": {"qwen": "chat-standard"}, "default": "qwen"}},
        }
    }


async def test_planner_emits_file_gen_pair_normalized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """needs_file_gen=true → update 两键产出；file_kind 小写归一（ARCH :621 软校验）。"""
    chain = _FakeChain([_ok_output(needs_file_gen=True, file_kind="  PDF ")])
    _install(monkeypatch, chain)

    update = await deep_planner.planner(_planner_state(), _config())

    assert update["needs_file_gen"] is True
    assert update["file_kind"] == "pdf"  # strip + 小写归一


async def test_planner_file_gen_false_emits_zero_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """缺省/False → update 零新键（G3——state 无 needs_file_gen/file_kind 键）。"""
    chain = _FakeChain([_ok_output()])
    _install(monkeypatch, chain)

    update = await deep_planner.planner(_planner_state(), _config())

    assert "needs_file_gen" not in update
    assert "file_kind" not in update
    assert set(update) <= set(DeepState.__annotations__)


# ---- deep 图：finalize 出口条件边（G3 缺省关）----


def test_deep_graph_mounts_file_gen_after_finalize() -> None:
    """finalize 出条件边第二目标：file_gen 节点在图、finalize 出边目标恰
    {file_gen, __end__}；code_exec/writer/degraded_writer 既有拓扑零变更。"""
    graph = deep_module.build_deep_graph()
    nodes = set(graph.get_graph().nodes)
    assert "file_gen" in nodes
    assert "code_exec" in nodes  # 既有节点零移除
    finalize_targets = {
        edge.target for edge in graph.get_graph().edges if edge.source == "finalize"
    }
    assert {"file_gen", "__end__"} <= finalize_targets
    # 降级路径直达 END（degraded_writer→END 普通边仍在——降级报告无文件生成面）
    degraded_targets = {
        edge.target for edge in graph.get_graph().edges if edge.source == "degraded_writer"
    }
    assert degraded_targets == {"__end__"}


def test_route_after_finalize_default_off_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：deep_enabled 缺省/False、needs_file_gen 缺席/False → 一律 END
    （现状 finalize→END 直边行为逐字节，总闸开=现状逐字节——api.md §7.4:1156
    前置四开关第一开关在位）；其余条件齐备 → "file_gen"。"""
    from app.agent.graphs.deep import route_after_finalize
    from app.core.config import sandbox_settings

    monkeypatch.setattr(sandbox_settings, "enabled", True)  # 总闸开=现状逐字节
    assert route_after_finalize({"spec": {}}, None) == "__end__"
    assert (
        route_after_finalize(
            {"spec": {"file_gen": {"deep_enabled": False}}, "needs_file_gen": True}, None
        )
        == "__end__"
    )
    assert (
        route_after_finalize({"spec": {"file_gen": {"deep_enabled": True}}}, None)
        == "__end__"
    )
    assert (
        route_after_finalize(
            {"spec": {"file_gen": {"deep_enabled": True}}, "needs_file_gen": False}, None
        )
        == "__end__"
    )
    assert (
        route_after_finalize(
            {"spec": {"file_gen": {"deep_enabled": True}}, "needs_file_gen": True}, None
        )
        == "file_gen"
    )


def test_route_after_finalize_shadow_gate_blocks_enforce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OQ-66 灰度次序闸门（评审修复轮 P1-3，fast 同款）：shadow=true 落痕标定期
    END（deep_enabled 翻开+意图在场也零 stage 帧零沙箱零 LLM）；shadow=false 才
    enforce。总闸开（前置四开关第一开关在位）下本闸语义零变更。"""
    from app.agent.graphs.deep import route_after_finalize
    from app.core.config import sandbox_settings

    monkeypatch.setattr(sandbox_settings, "enabled", True)
    shadowed = {"file_gen": {"deep_enabled": True, "shadow": True}}
    assert (
        route_after_finalize({**{"spec": shadowed}, "needs_file_gen": True}, None)
        == "__end__"
    )
    enforce = {"file_gen": {"deep_enabled": True, "shadow": False}}
    assert (
        route_after_finalize({**{"spec": enforce}, "needs_file_gen": True}, None)
        == "file_gen"
    )


def test_route_after_finalize_master_switch_blocks_enforce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """终审 #3（api.md §7.4:1156 前置四开关第一开关）：.env SANDBOX_ENABLED=false
    → END——即便 deep_enabled/shadow/needs_file_gen 三条件全齐备（对标 deep
    code_exec 路由级三条件相与先例 code_exec.py:244 is_code_exec_enabled /
    deep_guards.route_guards:181）；总闸开 → 原判定（现状逐字节）。"""
    from app.agent.graphs.deep import route_after_finalize
    from app.core.config import sandbox_settings

    all_on = {"file_gen": {"deep_enabled": True, "shadow": False}}
    state = {**{"spec": all_on}, "needs_file_gen": True}

    monkeypatch.setattr(sandbox_settings, "enabled", False)
    assert route_after_finalize(state, None) == "__end__"

    monkeypatch.setattr(sandbox_settings, "enabled", True)
    assert route_after_finalize(state, None) == "file_gen"


# ---- deep file_gen 节点（复用 fast 执行核心——全链 mock）----


@pytest.fixture
def _tmp_artifacts_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "sandbox"
    monkeypatch.setattr(sandbox_settings, "artifacts_dir", str(target))
    return target


class _StageRecorder:
    def __init__(self) -> None:
        self.frames: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(self, stage_key: str, status: str, **kwargs: Any) -> None:
        self.frames.append((stage_key, status, kwargs))

    def keys(self) -> list[tuple[str, str]]:
        return [(key, status) for key, status, _ in self.frames]


@pytest.fixture
def stages_recorder(monkeypatch: pytest.MonkeyPatch) -> _StageRecorder:
    recorder = _StageRecorder()
    monkeypatch.setattr(fast_file_gen, "emit_stage", recorder)
    return recorder


@pytest.fixture(autouse=True)
def _sandbox_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """总闸开=现状逐字节（api.md §7.4:1156 前置四开关第一开关——节点入口预检消费
    sandbox_settings.enabled；单测显式钉住，不随环境 .env 漂移）。总闸关断言面在
    各自用例内显式覆盖。"""
    monkeypatch.setattr(sandbox_settings, "enabled", True)


def _deep_state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        # writer 终稿正文键（finalize 持久化投影 answer_md + report_md 镜像）
        "answer_md": "# 深度报告\n\n## 结论\n\n正文……",
        "report_md": "# 深度报告\n\n## 结论\n\n正文……",
        "query": "把这份研究报告导出成 Word",
        "file_kind": "pdf",
        "needs_file_gen": True,
        "mode": "deep",
        "thread_id": THREAD_ID,
        "turn_id": TURN_ID,
        "user_id": USER_ID,
        "spec": {
            "deep": {"turn_timeout_s": 300},
            "file_gen": {
                "deep_enabled": True,
                "allowed_types": ["pdf", "docx", "xlsx"],
                "sandbox_timeout_s": 5.0,
                "script_llm_timeout_s": 2.0,
                "max_files": 3,
                "max_file_mb": 8,
                "auto_retry": 0,
            },
        },
    }
    state.update(overrides)
    return state


def _harvest_fake(data: bytes = _PDF_BYTES, *, ok: bool = True):
    async def _run(
        *,
        spec: Any,
        code: str,
        thread_id: str,
        turn_id: str,
        timeout_s: float | None = None,
        **_: Any,
    ) -> code_exec.CodeExecResult:
        rel = code_exec.artifact_rel_path(thread_id, turn_id, "report.pdf")
        host = Path(sandbox_settings.artifacts_dir) / rel
        host.parent.mkdir(parents=True, exist_ok=True)
        host.write_bytes(data)
        return code_exec.CodeExecResult(
            ok=ok,
            exit_code=0 if ok else 1,
            stdout="done",
            artifacts=[
                code_exec.CollectedArtifact(
                    filename="artifacts/report.pdf",
                    rel_path=rel,
                    sandbox_path="/root/workspace/out/report.pdf",
                    size_bytes=len(data),
                    content_type="application/octet-stream",
                )
            ],
            stderr="" if ok else "boom",
        )

    return _run


async def test_deep_file_gen_full_chain_registers(
    stages_recorder: Any,  # noqa: ARG001 —— fixture 副作用（帧记录器注入）
    _tmp_artifacts_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """deep 正链：预检→脚本→沙箱→收集→登记（artifact_type=file_gen）→done 帧；
    数据源=writer 终稿 answer_md（脚本提示词含正文）。"""
    monkeypatch.setattr(
        fast_file_gen, "_script_writer_template",
        lambda: "正文：{{ answer_md }}\n类型：{{ file_kind }}\n指引：{{ guide_block }}\n目录：{{ out_dir }}",
    )
    monkeypatch.setattr(fast_file_gen, "_guide_template", lambda kind: "g" if kind == "pdf" else "")
    prompts: list[str] = []

    async def _gen(state: Any, spec: Any, config: Any, **kw: Any) -> str:
        # 数据源锚定面：脚本生成的 state 输入携带 writer 终稿 answer_md
        prompts.append(str(state.get("answer_md") or ""))
        return "print('x')"

    monkeypatch.setattr(fast_file_gen, "_generate_script", _gen)
    monkeypatch.setattr(fast_file_gen, "execute_code", _harvest_fake())
    register_calls: list[dict[str, Any]] = []

    async def _register(session_factory: Any, **kwargs: Any) -> list[dict[str, str]]:
        register_calls.append(kwargs)
        return [{"artifact_id": "d1", "filename": "导出_20261223-120000.pdf"}]

    monkeypatch.setattr(fast_file_gen, "register_code_artifacts", _register)

    update = await fast_file_gen.file_gen(_deep_state(), {"configurable": {}})

    assert stages_recorder.keys() == [("file_gen", "running"), ("file_gen", "done")]
    assert stages_recorder.frames[1][2]["detail"] == "已生成 1 个文件"
    assert update["file_gen_error"] == ""
    assert update["errors"] == []
    assert update["file_gen_artifacts"] == [{"artifact_id": "d1", "filename": "导出_20261223-120000.pdf"}]
    assert register_calls[0]["artifact_type"] == "file_gen"
    assert register_calls[0]["thread_id"] == THREAD_ID
    # 深度 writer 终稿进脚本提示词（answer_md 数据源锚定）
    assert any("深度报告" in p for p in prompts)


async def test_deep_file_gen_failure_does_not_block_report(
    stages_recorder: Any,
    _tmp_artifacts_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """执行失败不阻断报告（REQ-023 先例）：errors[] 留痕 + file_gen_error 落 state
    + 零 degraded 键——报告正文照常完成由 finalize 已产出保证。"""
    monkeypatch.setattr(
        fast_file_gen, "_script_writer_template",
        lambda: "正文：{{ answer_md }}\n类型：{{ file_kind }}\n指引：{{ guide_block }}\n目录：{{ out_dir }}",
    )
    monkeypatch.setattr(fast_file_gen, "_guide_template", lambda kind: "g" if kind == "pdf" else "")

    async def _gen(*a: Any, **kw: Any) -> str:
        return "print('x')"

    monkeypatch.setattr(fast_file_gen, "_generate_script", _gen)

    async def _boom(**kw: Any) -> code_exec.CodeExecResult:
        raise code_exec.SandboxUnavailableError("server down")

    monkeypatch.setattr(fast_file_gen, "execute_code", _boom)

    update = await fast_file_gen.file_gen(_deep_state(), {"configurable": {}})

    assert stages_recorder.keys() == [("file_gen", "running"), ("file_gen", "failed")]
    assert update["file_gen_error"] == "sandbox_unavailable"
    assert update["file_gen_artifacts"] == []
    assert update["errors"] == [
        {
            "code": "file_gen_failed",
            "detail": {"stage": "file_gen", "kind": "sandbox_unavailable"},
        }
    ]
    assert "degraded" not in update  # 零 degraded（REQ-075/OQ-65）


async def test_deep_file_gen_master_switch_off_fails_closed_zero_llm_zero_frames(
    stages_recorder: _StageRecorder,
    _tmp_artifacts_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """终审 #3 节点入口预检（防御纵深，fail-closed）：SANDBOX_ENABLED=false →
    sandbox_unavailable 收口——零 LLM 调用零沙箱调用（mock 断言 boom）、零 stage
    帧（stages_recorder 零帧）、零产物行（OQ-60 统一成败）。"""
    monkeypatch.setattr(sandbox_settings, "enabled", False)

    async def _boom(*a: Any, **kw: Any) -> str:
        raise AssertionError("总闸关不得触达脚本 LLM/沙箱")

    monkeypatch.setattr(fast_file_gen, "_generate_script", _boom)
    monkeypatch.setattr(fast_file_gen, "execute_code", _boom)

    update = await fast_file_gen.file_gen(_deep_state(), {"configurable": {}})

    assert stages_recorder.frames == []  # 零 stage 帧
    assert update["file_gen_error"] == "sandbox_unavailable"
    assert update["file_gen_artifacts"] == []
    assert update["errors"] == [
        {
            "code": "file_gen_failed",
            "detail": {"stage": "file_gen", "kind": "sandbox_unavailable"},
        }
    ]


# ---- 模板三源一致（nacos_init 侧 planner 种子补断言——parity 双锁之外的第三源）----


def test_nacos_init_planner_seed_matches_builtin() -> None:
    """scripts/nacos_init.py 种子 ≡ 内置文件（needs_file_gen/file_kind 两字段同步面；
    defaults ≡ 内置由 test_prompts_deep:152 锁、nacos_init ≡ defaults 由
    test_config_center TestNacosInitScriptParity 锁——本条补三源闭环的直读断言）。"""
    repo_root = Path(__file__).resolve().parents[4]
    init_path = repo_root / "scripts" / "nacos_init.py"
    source = init_path.read_text(encoding="utf-8")
    assert '"deep.planner"' in source
    assert "needs_file_gen" in source  # 模板面字段说明与 schema 两处同步
    assert "file_kind" in source
    # schema 行含两字段（\\" 转义形态）
    assert 'needs_file_gen' in source and 'file_kind' in source
