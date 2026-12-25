"""unit：code_exec 工具与沙箱客户端（M4 批次 1 段 1——全 mock 零网络，REQ-023 执行面）。

契约锚点：
- docs/m4-initiation-20261128.md:23-24（REQ-023：执行受超时与资源限制约束〔Agent Spec〕、
  失败不阻断报告——失败语义经异常分类与结果字段承载，图接线归段 2）；
- nacos-config.md:249-252（Agent Spec code_exec 四键——timeout_s/cpu_limit/mem_limit_mb
  经 spec.deep 节读取，缺省 120/1.0/1024 与 defaults.py:199-202 一致）；
- 盘点 decisions（2026-11-29）：产物收割写 SANDBOX_ARTIFACTS_DIR 轮次子目录
  threads/{tid}/artifacts/turn{turn_id 前 8 位}/{basename}、filename 展示形态
  artifacts/{basename}（§5.2 冻结例前缀）、basename 白名单+长度上限+禁路径分隔符与 ..、
  临时沙箱用完即销毁、API key 经 OPEN_SANDBOX_API_KEY 无前缀声明。
零网络纪律：SDK 调用全部经模块级 seam 函数（_create_sandbox/_run_command/_write_file/
_list_dir/_read_bytes/_destroy），本测全量 monkeypatch——opensandbox 包自身不 import。
活体行为已由 2026-11-29 前提探针实证（8/8 过：create 1.8s/resource 限幅/run exit_code/
list 元数据/read_bytes 逐字节/get_file_info 对账/destroy 零容器残留；命令超时形态=
exit_code=-1 + error.name='CommandExecError' + traceback=['signal: killed']）。
"""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.agent.tools import code_exec
from app.core.config import sandbox_settings


# ---- 测试假体（SDK 形态假体——属性面与 opensandbox 1.1.1 对齐）----


def _fake_sandbox() -> SimpleNamespace:
    return SimpleNamespace(id="sbx-1234abcd-0000-1111-2222-333344445555")


def _fake_execution(exit_code: int | None, text: str, error: object | None = None) -> SimpleNamespace:
    return SimpleNamespace(exit_code=exit_code, text=text, error=error, complete=None)


def _fake_entry(path: str, size: int, entry_type: str = "file") -> SimpleNamespace:
    return SimpleNamespace(path=path, entry_type=entry_type, size=size)


@pytest.fixture
def _tmp_artifacts_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(sandbox_settings, "artifacts_dir", str(tmp_path / "sandbox"))
    return tmp_path / "sandbox"


# ---- 四键解析（spec.deep 节经 config_center spec 快照）----


def test_resolve_params_reads_spec_and_falls_back_to_defaults() -> None:
    spec = {"deep": {"code_exec_timeout_s": 30, "code_exec_cpu_limit": 2.0, "code_exec_mem_limit_mb": 512}}
    assert code_exec.resolve_code_exec_params(spec) == (30.0, 2.0, 512)

    assert code_exec.resolve_code_exec_params({}) == (120.0, 1.0, 1024)  # 缺省=契约初值
    bad = {"deep": {"code_exec_timeout_s": "abc", "code_exec_cpu_limit": None, "code_exec_mem_limit_mb": -1}}
    assert code_exec.resolve_code_exec_params(bad) == (120.0, 1.0, 1024)  # 非法回落缺省（guard 不抛）


def test_resolve_params_no_negative_or_zero_timeout() -> None:
    spec = {"deep": {"code_exec_timeout_s": 0}}
    timeout_s, _, _ = code_exec.resolve_code_exec_params(spec)
    assert timeout_s > 0  # 超时窗恒正（0=不设限语义不允许进执行窗）


# ---- 双开关相与（盘点 decision：SANDBOX_ENABLED ∧ spec.deep.code_exec_enabled）----


def test_is_code_exec_enabled_requires_both_switches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_settings, "enabled", False)
    spec_on = {"deep": {"code_exec_enabled": True}}
    spec_off = {"deep": {"code_exec_enabled": False}}

    assert code_exec.is_code_exec_enabled(spec_on) is False  # 总闸关=关
    monkeypatch.setattr(sandbox_settings, "enabled", True)
    assert code_exec.is_code_exec_enabled(spec_off) is False  # spec 关=关
    assert code_exec.is_code_exec_enabled(spec_on) is True  # 双开=开
    assert code_exec.is_code_exec_enabled({}) is False  # spec 缺键=关（灰度安全）


# ---- basename 白名单归一（盘点 decision：白名单+长度上限+禁路径分隔符与 ..）----


def test_sanitize_basename_keeps_safe_characters() -> None:
    assert code_exec.sanitize_artifact_basename("trend.png") == "trend.png"
    assert code_exec.sanitize_artifact_basename("数据 表(1).csv") == "_____1_.csv"


def test_sanitize_basename_strips_path_separators_and_dotdot() -> None:
    assert "/" not in code_exec.sanitize_artifact_basename("../../etc/passwd")
    assert ".." not in code_exec.sanitize_artifact_basename("a..b".replace("a..b", ".."))
    assert code_exec.sanitize_artifact_basename("..") != ".."
    assert code_exec.sanitize_artifact_basename(".") != "."
    assert code_exec.sanitize_artifact_basename("") != ""


def test_sanitize_basename_caps_length() -> None:
    long_name = "x" * 300 + ".png"
    result = code_exec.sanitize_artifact_basename(long_name)
    assert len(result) <= 128
    assert result.endswith(".png")  # 保留扩展名尾段


# ---- rel_path / filename 形态（盘点 decision 7/8）----


def test_artifact_paths_shape() -> None:
    rel = code_exec.artifact_rel_path("7d2f0a1e-1111-2222-3333-444455556666", "c31b9d74-abcd-0000-1111-222233334444", "trend.png")
    assert rel == "threads/7d2f0a1e-1111-2222-3333-444455556666/artifacts/turnc31b9d74/trend.png"
    assert code_exec.artifact_display_name("trend.png") == "artifacts/trend.png"


def test_artifact_rel_path_rejects_escape() -> None:
    with pytest.raises(code_exec.ArtifactValidationError):
        code_exec.artifact_rel_path("../escape", "c31b9d74", "trend.png")


def test_guess_content_type() -> None:
    assert code_exec.guess_content_type("trend.png") == "image/png"
    assert code_exec.guess_content_type("report.md") == "text/markdown"
    assert code_exec.guess_content_type("blob.bin") == "application/octet-stream"


def test_cpu_quantity_formatting() -> None:
    """resource.cpu 串映射：整值去小数尾（活体探针实证 "1" 形态）、非整值保留。"""
    assert code_exec._cpu_quantity(1.0) == "1"
    assert code_exec._cpu_quantity(2.0) == "2"
    assert code_exec._cpu_quantity(0.5) == "0.5"


# ---- 客户端执行面（全 mock 五 seam；断言 SDK 形态参数与生命周期）----


def _patch_seams(
    monkeypatch: pytest.MonkeyPatch,
    *,
    sandbox: SimpleNamespace | None,
    execution: SimpleNamespace | None,
    entries: list[SimpleNamespace] | None = None,
    contents: dict[str, bytes] | None = None,
    create_exc: Exception | None = None,
    run_exc: Exception | None = None,
    destroy_exc: Exception | None = None,
) -> dict[str, AsyncMock]:
    """全量替换五 seam；返回调用记录器供断言（SDK 形态参数面）。"""
    calls: dict[str, AsyncMock] = {
        "create": AsyncMock(return_value=sandbox) if create_exc is None else AsyncMock(side_effect=create_exc),
        "write": AsyncMock(return_value=None),
        "run": AsyncMock(return_value=execution) if run_exc is None else AsyncMock(side_effect=run_exc),
        "list": AsyncMock(return_value=entries or []),
        "read": AsyncMock(side_effect=lambda sb, path: (contents or {}).get(path, b"")),
        "destroy": AsyncMock(return_value=None) if destroy_exc is None else AsyncMock(side_effect=destroy_exc),
    }
    monkeypatch.setattr(code_exec, "_create_sandbox", calls["create"])
    monkeypatch.setattr(code_exec, "_write_file", calls["write"])
    monkeypatch.setattr(code_exec, "_run_command", calls["run"])
    monkeypatch.setattr(code_exec, "_list_dir", calls["list"])
    monkeypatch.setattr(code_exec, "_read_bytes", calls["read"])
    monkeypatch.setattr(code_exec, "_destroy", calls["destroy"])
    return calls


@pytest.mark.asyncio
async def test_execute_happy_path_harvests_and_destroys(
    _tmp_artifacts_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sb = _fake_sandbox()
    entries = [
        _fake_entry("/root/workspace/out/trend.png", 13),
        _fake_entry("/root/workspace/out", 0, entry_type="directory"),
        _fake_entry("/root/workspace/out/_ai_search_exec.py", 10),  # 执行器脚本自身不是产物
    ]
    contents = {"/root/workspace/out/trend.png": b"PNGDATA-BYTES"}
    calls = _patch_seams(
        monkeypatch, sandbox=sb, execution=_fake_execution(0, "done\n"),
        entries=entries, contents=contents,
    )

    client = code_exec.SandboxCodeClient(
        api_key="k", domain="127.0.0.1:8801", artifacts_dir=str(_tmp_artifacts_dir)
    )
    result = await client.run_code(
        code="print('hi')",
        thread_id="7d2f0a1e-1111-2222-3333-444455556666",
        turn_id="c31b9d74-abcd-0000-1111-222233334444",
        timeout_s=10.0,
        cpu_limit=1.0,
        mem_limit_mb=512,
    )

    assert result.ok is True
    assert result.exit_code == 0
    assert result.stdout == "done\n"
    assert result.sandbox_id == sb.id
    assert len(result.artifacts) == 1
    art = result.artifacts[0]
    assert art.sandbox_path == "/root/workspace/out/trend.png"
    assert art.size_bytes == 13
    assert art.filename == "artifacts/trend.png"
    assert art.rel_path == "threads/7d2f0a1e-1111-2222-3333-444455556666/artifacts/turnc31b9d74/trend.png"
    # 宿主落盘核验：内容与锚定目录
    host_file = _tmp_artifacts_dir / "threads" / "7d2f0a1e-1111-2222-3333-444455556666" / "artifacts" / "turnc31b9d74" / "trend.png"
    assert host_file.read_bytes() == b"PNGDATA-BYTES"

    # SDK 形态参数面：四键资源参数透传（resource 串映射在真实 seam 内，见
    # test_cpu_quantity_formatting）+ 脚本经 files 写入非 shell 内插 + finally 销毁
    create_kwargs = calls["create"].call_args.kwargs
    assert create_kwargs["cpu_limit"] == 1.0
    assert create_kwargs["mem_limit_mb"] == 512
    assert create_kwargs["lifetime_s"] >= 60.0  # server 契约：body.timeout ≥ 60s（integration 活体实证 422 面）
    assert create_kwargs["api_key"] == "k"
    assert create_kwargs["domain"] == "127.0.0.1:8801"
    script_writes = [c.args[1] for c in calls["write"].call_args_list]
    assert any(p.endswith("_ai_search_exec.py") for p in script_writes)
    run_cmd = calls["run"].call_args.args[1]
    assert "python3" in run_cmd and "mkdir -p" in run_cmd
    assert calls["destroy"].await_count == 1  # 临时沙箱用完即销毁


@pytest.mark.asyncio
async def test_execute_create_failure_raises_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patch_seams(monkeypatch, sandbox=None, execution=None, create_exc=ConnectionError("refused"))

    client = code_exec.SandboxCodeClient(api_key="k", domain="d", artifacts_dir=".")
    with pytest.raises(code_exec.SandboxUnavailableError):
        await client.run_code(code="x", thread_id="7d2f0a1e", turn_id="c31b9d74", timeout_s=5, cpu_limit=1, mem_limit_mb=256)
    assert calls["destroy"].await_count == 0  # 未建沙箱无需销毁


@pytest.mark.asyncio
async def test_execute_command_timeout_classified_and_destroys(
    monkeypatch: pytest.MonkeyPatch, _tmp_artifacts_dir: Path
) -> None:
    """server 侧超时形态（活体探针实证）：exit_code=-1 + error.name='CommandExecError'。"""
    sb = _fake_sandbox()
    timeout_error = SimpleNamespace(name="CommandExecError", value="-1", traceback=["signal: killed"])
    calls = _patch_seams(
        monkeypatch, sandbox=sb, execution=_fake_execution(-1, "", error=timeout_error), entries=[]
    )
    client = code_exec.SandboxCodeClient(api_key="k", domain="d", artifacts_dir=str(_tmp_artifacts_dir))
    with pytest.raises(code_exec.CodeExecutionTimeoutError):
        await client.run_code(code="import time; time.sleep(99)", thread_id="t1", turn_id="u1", timeout_s=1, cpu_limit=1, mem_limit_mb=256)
    assert calls["destroy"].await_count == 1  # 失败路径也销毁


@pytest.mark.asyncio
async def test_execute_nonzero_exit_with_sdk_command_exec_error_is_not_timeout(
    monkeypatch: pytest.MonkeyPatch, _tmp_artifacts_dir: Path
) -> None:
    """真实 SDK 形态（2026-11-30 活体实证）：**任何**非零退出都带
    exit_code=N + error(CommandExecError, value='N', traceback=['exit status N'])——
    error.name 不区分超时与脚本失败。此前 `_timeout_error_signature` 只看 name，
    把 ImportError 等秒败全判成超时并在收割前上抛（M4 A11 活体轮真因）。"""
    sb = _fake_sandbox()
    script_error = SimpleNamespace(name="CommandExecError", value="1", traceback=["exit status 1"])
    entries = [_fake_entry("/root/workspace/out/partial.csv", 5)]
    calls = _patch_seams(
        monkeypatch, sandbox=sb, execution=_fake_execution(1, "", error=script_error),
        entries=entries, contents={"/root/workspace/out/partial.csv": b"a,b\n"},
    )
    client = code_exec.SandboxCodeClient(api_key="k", domain="d", artifacts_dir=str(_tmp_artifacts_dir))
    result = await client.run_code(
        code="import matplotlib",
        thread_id="7d2f0a1e-1111-2222-3333-444455556666",
        turn_id="c31b9d74-abcd-0000-1111-222233334444",
        timeout_s=60,
        cpu_limit=1, mem_limit_mb=256,
    )
    assert result.ok is False and result.exit_code == 1
    assert len(result.artifacts) == 1  # 收割不被脚本失败阻断
    assert calls["list"].await_count == 1
    assert calls["destroy"].await_count == 1


def test_timeout_signature_requires_killed_signal() -> None:
    """超时签名=exit_code=-1 ∧ traceback 含 signal: killed（活体探针实证形态）；
    仅 name=CommandExecError 不构成超时。"""
    killed = SimpleNamespace(name="CommandExecError", value="-1", traceback=["signal: killed"])
    assert code_exec._timeout_error_signature(_fake_execution(-1, "", error=killed)) is True
    exited = SimpleNamespace(name="CommandExecError", value="3", traceback=["exit status 3"])
    assert code_exec._timeout_error_signature(_fake_execution(3, "", error=exited)) is False
    assert code_exec._timeout_error_signature(_fake_execution(0, "")) is False


def test_stderr_head_from_execution_logs() -> None:
    """stderr 头部（诊断面）：execution.logs.stderr 逐条 text 拼接、截断、缺失回落空串。"""
    msg = SimpleNamespace(text="Traceback (most recent call last):\n")
    logs = SimpleNamespace(stderr=[msg, SimpleNamespace(text="ModuleNotFoundError: No module named 'x'")])
    assert code_exec.stderr_head(SimpleNamespace(logs=logs)) == (
        "Traceback (most recent call last):\nModuleNotFoundError: No module named 'x'"
    )
    assert code_exec.stderr_head(SimpleNamespace(logs=None)) == ""
    assert code_exec.stderr_head(object()) == ""


@pytest.mark.asyncio
async def test_execute_wall_clock_timeout_via_wait_for(monkeypatch: pytest.MonkeyPatch) -> None:
    """wait_for 兜底：seam 卡死（模拟挂起）→ asyncio.TimeoutError → 同分类。"""
    sb = _fake_sandbox()

    async def _hang(sb: object, command: str, **kwargs: object) -> None:
        await asyncio.sleep(30)

    calls = _patch_seams(monkeypatch, sandbox=sb, execution=None)
    calls["run"].side_effect = _hang
    client = code_exec.SandboxCodeClient(api_key="k", domain="d", artifacts_dir=".")
    with pytest.raises(code_exec.CodeExecutionTimeoutError):
        await client.run_code(code="x", thread_id="t1", turn_id="u1", timeout_s=0.2, cpu_limit=1, mem_limit_mb=256)


@pytest.mark.asyncio
async def test_execute_nonzero_exit_harvests_with_ok_false(
    monkeypatch: pytest.MonkeyPatch, _tmp_artifacts_dir: Path
) -> None:
    sb = _fake_sandbox()
    entries = [_fake_entry("/root/workspace/out/partial.csv", 5)]
    _patch_seams(
        monkeypatch, sandbox=sb, execution=_fake_execution(2, "traceback head"),
        entries=entries, contents={"/root/workspace/out/partial.csv": b"a,b\n"},
    )
    client = code_exec.SandboxCodeClient(api_key="k", domain="d", artifacts_dir=str(_tmp_artifacts_dir))
    result = await client.run_code(
        code="raise SystemExit(2)",
        thread_id="7d2f0a1e-1111-2222-3333-444455556666",
        turn_id="c31b9d74-abcd-0000-1111-222233334444",
        timeout_s=5,
        cpu_limit=1,
        mem_limit_mb=256,
    )
    assert result.ok is False
    assert result.exit_code == 2
    assert result.stdout == "traceback head"
    assert len(result.artifacts) == 1  # 非零退出不阻断收割（部分产物照常可下）


@pytest.mark.asyncio
async def test_execute_destroy_failure_swallowed(monkeypatch: pytest.MonkeyPatch, _tmp_artifacts_dir: Path) -> None:
    _patch_seams(
        monkeypatch, sandbox=_fake_sandbox(), execution=_fake_execution(0, "ok"),
        entries=[], destroy_exc=RuntimeError("destroy boom"),
    )
    client = code_exec.SandboxCodeClient(api_key="k", domain="d", artifacts_dir=str(_tmp_artifacts_dir))
    result = await client.run_code(code="x", thread_id="t1", turn_id="u1", timeout_s=5, cpu_limit=1, mem_limit_mb=256)
    assert result.ok is True  # 清理失败不掩盖主结果


@pytest.mark.asyncio
async def test_execute_per_file_harvest_failure_collected(
    monkeypatch: pytest.MonkeyPatch, _tmp_artifacts_dir: Path
) -> None:
    sb = _fake_sandbox()
    entries = [
        _fake_entry("/root/workspace/out/good.png", 4),
        _fake_entry("/root/workspace/out/bad.bin", 99),
    ]
    contents = {"/root/workspace/out/good.png": b"OKOK"}

    async def _read(sb: object, path: str) -> bytes:
        if path.endswith("bad.bin"):
            raise RuntimeError("read boom")
        return contents[path]

    _patch_seams(monkeypatch, sandbox=sb, execution=_fake_execution(0, "ok"), entries=entries)
    # 覆写 read seam 为按路径判定的假体
    monkeypatch.setattr(code_exec, "_read_bytes", _read)
    client = code_exec.SandboxCodeClient(api_key="k", domain="d", artifacts_dir=str(_tmp_artifacts_dir))
    result = await client.run_code(
        code="x",
        thread_id="7d2f0a1e-1111-2222-3333-444455556666",
        turn_id="c31b9d74-abcd-0000-1111-222233334444",
        timeout_s=5,
        cpu_limit=1,
        mem_limit_mb=256,
    )
    assert len(result.artifacts) == 1
    # 单文件失败不整体中断（逐文件收集，技能 §六规则 3）；条目=basename + 异型摘要
    assert len(result.failures) == 1 and result.failures[0].startswith("bad.bin:")


# ---- 工具包装面（开关门禁 + 参数解析 + 客户端构造）----


@pytest.mark.asyncio
async def test_execute_code_gates_on_enabled_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_settings, "enabled", False)
    with pytest.raises(code_exec.CodeExecDisabledError):
        await code_exec.execute_code(spec={"deep": {"code_exec_enabled": True}}, code="x", thread_id="t", turn_id="u")


@pytest.mark.asyncio
async def test_execute_code_resolves_spec_and_delegates(monkeypatch: pytest.MonkeyPatch, _tmp_artifacts_dir: Path) -> None:
    monkeypatch.setattr(sandbox_settings, "enabled", True)
    monkeypatch.setattr(sandbox_settings, "api_base_url", "http://127.0.0.1:8801")
    monkeypatch.setattr(sandbox_settings, "open_sandbox_api_key", __import__("pydantic").SecretStr("k"))
    # SANDBOX_IMAGE env 化（修复批）：生产装配从 settings 读镜像名，不再硬取常量
    monkeypatch.setattr(sandbox_settings, "image", "opensandbox-python-node:1.1")

    captured: dict = {}

    class _FakeClient:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

        async def run_code(self, **kwargs: object) -> code_exec.CodeExecResult:
            captured.update(kwargs)
            return code_exec.CodeExecResult(ok=True, exit_code=0, stdout="", artifacts=[], failures=[], duration_ms=1, sandbox_id="s")

    monkeypatch.setattr(code_exec, "SandboxCodeClient", _FakeClient)
    spec = {"deep": {"code_exec_timeout_s": 42, "code_exec_cpu_limit": 2.0, "code_exec_mem_limit_mb": 512}}
    result = await code_exec.execute_code(
        spec=spec, code="print(1)", thread_id="7d2f0a1e-1111-2222-3333-444455556666", turn_id="c31b9d74-abcd-0000-1111-222233334444"
    )
    assert result.ok is True
    assert captured["timeout_s"] == 42.0
    assert captured["cpu_limit"] == 2.0
    assert captured["mem_limit_mb"] == 512
    assert captured["api_key"] == "k"
    assert captured["domain"] == "127.0.0.1:8801"
    assert captured["image"] == "opensandbox-python-node:1.1"


# ---- 评审修复轮：F4 沙箱出网面（network_policy deny-all）+ F6 收割面上限 ----


def test_create_sandbox_wires_deny_all_network_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """F4【high】：沙箱创建必须携带 deny-all egress 策略（缺省全量出网=LLM 代码可
    外联互联网与宿主全栈——活体实证 external/host 全 REACHABLE）；策略对象形态=
    NetworkPolicy(default_action="deny", egress=None)（SDK models.sandboxes）。"""
    captured: dict = {}

    class _FakePolicy:
        def __init__(self, **kwargs: object) -> None:
            captured["policy"] = kwargs

    class _FakeSandbox:
        @staticmethod
        async def create(**kwargs: object) -> object:
            captured["create_kwargs"] = kwargs
            return SimpleNamespace(id="sbx")

    fake_sdk = SimpleNamespace(
        sandbox=SimpleNamespace(Sandbox=_FakeSandbox),
        config=SimpleNamespace(ConnectionConfig=lambda **kw: SimpleNamespace(**kw)),
        models=SimpleNamespace(sandboxes=SimpleNamespace(NetworkPolicy=_FakePolicy)),
    )
    monkeypatch.setattr(code_exec, "_load_sdk", lambda: fake_sdk)

    import asyncio

    sandbox = asyncio.run(
        code_exec._create_sandbox(
            api_key="k",
            domain="127.0.0.1:8801",
            image="img",
            lifetime_s=120.0,
            ready_timeout_s=60.0,
            cpu_limit=1.0,
            mem_limit_mb=512,
        )
    )
    assert sandbox is not None
    assert captured["policy"] == {"default_action": "deny", "egress": None}
    network_policy = captured["create_kwargs"]["network_policy"]
    assert isinstance(network_policy, _FakePolicy)  # 策略对象直传 create（非缺省缺席）


# ---- 产物行登记 register_code_artifacts（M7 批次 2 单元③：artifact_type 参数化；
#       假体沿 test_artifact_service.py 假会话范式——零网络零真库，ORM 行内存构造）----


class _RegisterSession:
    """登记路径最小会话假体：async context manager + add 记录 + commit 计数
    （register 自管 commit——短事务例外铁律 10）。"""

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.commits = 0

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.commits += 1

    async def __aenter__(self) -> "_RegisterSession":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


def _collected_artifact() -> code_exec.CollectedArtifact:
    return code_exec.CollectedArtifact(
        filename="artifacts/trend.png",
        rel_path="threads/7d2f0a1e-1111-2222-3333-444455556666/artifacts/turnc31b9d74/trend.png",
        sandbox_path="/root/workspace/out/trend.png",
        size_bytes=45210,
        content_type="image/png",
    )


_USER_ID = "00000000-0000-4000-8000-000000000001"


def _register(session: _RegisterSession, **kwargs: Any):
    import asyncio

    return asyncio.run(
        code_exec.register_code_artifacts(
            lambda: session,
            user_id=_USER_ID,
            thread_id="7d2f0a1e-1111-2222-3333-444455556666",
            turn_id="c31b9d74-abcd-0000-1111-222233334444",
            artifacts=[_collected_artifact()],
            **kwargs,
        )
    )


def test_register_artifacts_default_type_is_code_output_unchanged() -> None:
    """缺省行为逐字节不变（单元③灰度底线）：不传 artifact_type → 行落
    code_output、registered 返回五键字符串字典逐字节同形、自管 commit 恰一次。"""
    session = _RegisterSession()

    registered = _register(session)

    assert len(session.added) == 1
    row = session.added[0]
    from app.db.models import Artifact

    assert isinstance(row, Artifact)
    assert row.artifact_type == "code_output"  # 缺省=既有硬编码值
    assert row.filename == "artifacts/trend.png"
    assert row.rel_path == (
        "threads/7d2f0a1e-1111-2222-3333-444455556666/artifacts/turnc31b9d74/trend.png"
    )
    assert row.size_bytes == 45210
    assert row.content_type == "image/png"
    assert str(row.user_id) == _USER_ID
    assert row.id is not None  # uuid4 客户端承接
    assert session.commits == 1  # 自管 commit（短事务例外）不变
    assert registered == [
        {
            "artifact_id": str(row.id),
            "filename": "artifacts/trend.png",
            "rel_path": (
                "threads/7d2f0a1e-1111-2222-3333-444455556666/"
                "artifacts/turnc31b9d74/trend.png"
            ),
            "size_bytes": "45210",
            "content_type": "image/png",
        }
    ]  # 返回字典五键逐字节同形（deep_code_exec 节点消费面零漂移）


def test_register_artifacts_accepts_file_gen_type() -> None:
    """artifact_type=file_gen（M7/REQ-075）→ 行落 file_gen，其余字段与返回形态
    同缺省逐字节一致（登记参数化只动类型一列）。"""
    session = _RegisterSession()

    registered = _register(session, artifact_type="file_gen")

    row = session.added[0]
    assert row.artifact_type == "file_gen"
    assert registered[0]["filename"] == "artifacts/trend.png"
    assert registered[0]["size_bytes"] == "45210"
    assert session.commits == 1


@pytest.mark.asyncio
async def test_harvest_caps_oversize_single_file(
    monkeypatch: pytest.MonkeyPatch, _tmp_artifacts_dir: Path
) -> None:
    """F6：单文件超上限 → 元数据门控跳过（零 read_bytes 零落盘），failures 留痕。"""
    sb = _fake_sandbox()
    big = _fake_entry("/root/workspace/out/huge.bin", code_exec.MAX_ARTIFACT_FILE_BYTES + 1)
    read_calls: list[str] = []

    async def _read(sb: object, path: str) -> bytes:
        read_calls.append(path)
        return b"x"

    _patch_seams(monkeypatch, sandbox=sb, execution=_fake_execution(0, "ok"), entries=[big])
    monkeypatch.setattr(code_exec, "_read_bytes", _read)
    client = code_exec.SandboxCodeClient(api_key="k", domain="d", artifacts_dir=str(_tmp_artifacts_dir))
    result = await client.run_code(
        code="x",
        thread_id="7d2f0a1e-1111-2222-3333-444455556666",
        turn_id="c31b9d74-abcd-0000-1111-222233334444",
        timeout_s=5, cpu_limit=1, mem_limit_mb=256,
    )
    assert result.artifacts == []
    assert read_calls == []  # 元数据门控在 read 之前（零内存峰值面）
    assert len(result.failures) == 1 and "huge.bin" in result.failures[0]


@pytest.mark.asyncio
async def test_harvest_caps_file_count(
    monkeypatch: pytest.MonkeyPatch, _tmp_artifacts_dir: Path
) -> None:
    """F6：文件数超上限 → 超出部分跳过留痕（逐文件收集不中断）。"""
    sb = _fake_sandbox()
    entries = [
        _fake_entry(f"/root/workspace/out/f{i}.txt", 4)
        for i in range(code_exec.MAX_ARTIFACT_FILES + 2)
    ]
    contents = {e.path: b"data" for e in entries}
    calls = _patch_seams(
        monkeypatch, sandbox=sb, execution=_fake_execution(0, "ok"),
        entries=entries, contents=contents,
    )
    client = code_exec.SandboxCodeClient(api_key="k", domain="d", artifacts_dir=str(_tmp_artifacts_dir))
    result = await client.run_code(
        code="x",
        thread_id="7d2f0a1e-1111-2222-3333-444455556666",
        turn_id="c31b9d74-abcd-0000-1111-222233334444",
        timeout_s=5, cpu_limit=1, mem_limit_mb=256,
    )
    assert len(result.artifacts) == code_exec.MAX_ARTIFACT_FILES
    assert calls["read"].await_count == code_exec.MAX_ARTIFACT_FILES
    assert len(result.failures) == 2  # 超限两文件留痕


@pytest.mark.asyncio
async def test_harvest_caps_total_bytes(
    monkeypatch: pytest.MonkeyPatch, _tmp_artifacts_dir: Path
) -> None:
    """F6：累计字节超总量上限 → 后续文件跳过留痕（防磁盘耗尽）。"""
    sb = _fake_sandbox()
    half = code_exec.MAX_ARTIFACT_TOTAL_BYTES // 2 + 1
    entries = [
        _fake_entry("/root/workspace/out/a.bin", half),
        _fake_entry("/root/workspace/out/b.bin", half),  # 累计超限 → 跳过
        _fake_entry("/root/workspace/out/c.txt", 4),     # 也跳过（总量已超）
    ]
    contents = {"/root/workspace/out/a.bin": b"x"}
    calls = _patch_seams(
        monkeypatch, sandbox=sb, execution=_fake_execution(0, "ok"),
        entries=entries, contents=contents,
    )
    client = code_exec.SandboxCodeClient(api_key="k", domain="d", artifacts_dir=str(_tmp_artifacts_dir))
    result = await client.run_code(
        code="x",
        thread_id="7d2f0a1e-1111-2222-3333-444455556666",
        turn_id="c31b9d74-abcd-0000-1111-222233334444",
        timeout_s=5, cpu_limit=1, mem_limit_mb=256,
    )
    assert len(result.artifacts) == 1
    assert calls["read"].await_count == 1
    assert len(result.failures) == 2
