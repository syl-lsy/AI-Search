"""unit：KB 图片沙箱客户端 + 全局安全哨兵（REQ-072/A58，KB 图片管线批 2）。

钉住的面（方案 §3.F / §7.1 哨兵组 / ARCH §10 R50、R51、R54）：
- 出网放行**恰两个 host 名**（中继源 + 飞书下载域；`NetworkRule` 无端口粒度）；
- `code_exec` 创建调用恒 deny-all（egress=None）——F4 边界不被图片管线削弱；
- 生产代码飞书素材获取仅 lease 换临时 URL 一途（无 `download_media` /
  `store_image_material` 直连调用点复活）；
- 日志调用点参数名不含 ticket/token；
- 脚本模板零凭证字面量、任务清单 JSON 承载票据、清单解析容错、destroy 恒 finally、
  create 瞬态失败重试一次（E4）。
"""

import ast
import json
from pathlib import Path

import pytest

from app.rag import image_sandbox as mod
from app.rag.image_sandbox import (
    FEISHU_DOWNLOAD_HOST,
    IMAGE_CREATE_ATTEMPTS,
    IMAGE_JOB_SCRIPT_NAME,
    IMAGE_JOB_TASKS_NAME,
    ImageJobItem,
    ImageSandboxClient,
    SandboxJobUnavailable,
    build_egress_targets,
    parse_job_manifest,
    relay_host,
    render_job_script,
    render_tasks_payload,
)

_APP_DIR = Path(__file__).resolve().parents[2] / "app"


# ---- 出网放行（纯函数面）----


def test_relay_host_parsing() -> None:
    assert relay_host("http://host.docker.internal:8300") == "host.docker.internal"
    assert relay_host("http://127.0.0.1:8300") == "127.0.0.1"
    assert relay_host("") == "host.docker.internal"
    assert relay_host("https://relay.example.test/base") == "relay.example.test"


def test_egress_targets_exactly_two_last_labels_no_port() -> None:
    """放行目标**恰两个 host 名**（无端口/无协议/无路径——P0-1a schema）。"""
    targets = build_egress_targets("http://host.docker.internal:8300")
    assert set(targets) == {"host.docker.internal", FEISHU_DOWNLOAD_HOST}
    assert len(targets) == 2
    for target in targets:
        assert ":" not in target and "/" not in target and "://" not in target


class _FakeSdk:
    """最小 SDK 假体（NetworkRule/NetworkPolicy 构造器记参数）。"""

    class models:
        class sandboxes:
            calls: list[dict] = []

            class NetworkRule:
                def __init__(self, *, action: str, target: str) -> None:
                    self.action = action
                    self.target = target

            class NetworkPolicy:
                def __init__(self, *, default_action: str, egress) -> None:
                    self.default_action = default_action
                    self.egress = egress
                    _FakeSdk.models.sandboxes.calls.append(
                        {"default": default_action, "egress": egress}
                    )


def test_build_network_policy_two_allow_rules_default_deny() -> None:
    _FakeSdk.models.sandboxes.calls.clear()
    policy = mod.build_network_policy(_FakeSdk, "http://host.docker.internal:8300")
    assert policy.default_action == "deny"
    assert [rule.action for rule in policy.egress] == ["allow", "allow"]
    assert {rule.target for rule in policy.egress} == {
        "host.docker.internal",
        FEISHU_DOWNLOAD_HOST,
    }


# ---- 脚本/清单 ----


def test_script_template_has_no_credential_literals() -> None:
    script = render_job_script()
    lowered = script.lower()
    for forbidden in ("tenant_access_token", "app_secret", "authorization", "bearer"):
        assert forbidden not in lowered
    # 票据来自任务清单参数，不由脚本模板内插
    assert "sys.argv[1]" in script
    assert "internal-api-drive-stream.feishu.cn" in script  # lease URL host 白名单


def test_tasks_payload_carries_ticket_and_limits() -> None:
    payload = json.loads(
        render_tasks_payload(
            [ImageJobItem(node_id="fs:blk:img1", ticket="TICKET-PLAINTEXT")],
            relay_origin="http://host.docker.internal:8300",
            max_image_mb=10,
        )
    )
    assert payload["relay_origin"] == "http://host.docker.internal:8300"
    assert payload["max_image_mb"] == 10
    assert payload["long_edge_max"] == 2048
    assert payload["items"] == [{"node_id": "fs:blk:img1", "ticket": "TICKET-PLAINTEXT"}]


def test_parse_job_manifest_ok_and_failed_stage_mapping() -> None:
    payload = {
        "pillow": "13.0.0",
        "items": [
            {
                "node_id": "n1",
                "status": "ok",
                "stage": "done",
                "bytes": 100,
                "width": 10,
                "height": 20,
                "sha256": "a" * 64,
                "ext": "png",
                "content_type": "image/png",
            },
            {"node_id": "n2", "status": "failed", "stage": "lease", "error": "URLError"},
            {"node_id": "n3", "status": "failed", "stage": "sanitize", "error": "ValueError"},
            {"node_id": "n4", "status": "failed", "stage": "put", "error": "HTTPError"},
        ],
    }
    outcomes, pillow = parse_job_manifest("audit line\n" + json.dumps(payload))

    assert pillow == "13.0.0"
    by_id = {o.node_id: o for o in outcomes}
    assert by_id["n1"].ok and by_id["n1"].width == 10 and by_id["n1"].ext == "png"
    assert by_id["n2"].reason == "download_failed"
    assert by_id["n3"].reason == "image_invalid"
    assert by_id["n4"].reason == "store_failed"


def test_parse_job_manifest_garbage_returns_empty() -> None:
    assert parse_job_manifest("") == ([], "")
    assert parse_job_manifest("not json") == ([], "")
    assert parse_job_manifest('{"other": 1}') == ([], "")


def test_parse_job_manifest_incremental_jsonl_lines() -> None:
    """P1-2：脚本逐图增量打印 JSONL（每图一行）——解析**全部**清单行（非仅末行）。"""
    lines = [
        json.dumps({"node_id": "n1", "status": "ok", "bytes": 5, "ext": "png"}),
        json.dumps({"node_id": "n2", "status": "failed", "stage": "download", "error": "X"}),
        json.dumps({"summary": True, "pillow": "13.0.0", "processed": 2}),
    ]
    outcomes, pillow = parse_job_manifest("\n".join(lines))
    by_id = {o.node_id: o for o in outcomes}
    assert set(by_id) == {"n1", "n2"}
    assert by_id["n1"].ok is True
    assert by_id["n2"].reason == "download_failed"
    assert pillow == "13.0.0"


def test_manifest_fatal_detects_pillow_missing_and_version() -> None:
    """安全 P2-2：脚本头部 Pillow 缺失/主版本不符 → fatal 标记（fail-closed）。"""
    assert mod.manifest_fatal(json.dumps({"fatal": "pillow_missing", "items": []})) == "pillow_missing"
    assert mod.manifest_fatal('{"fatal": "pillow_version", "pillow": "14.0.0"}') == "pillow_version"
    assert mod.manifest_fatal(json.dumps({"items": [{"node_id": "n1", "status": "ok"}]})) is None


def test_script_template_has_deadline_and_incremental_flush() -> None:
    """P1-2：脚本带 deadline + 逐图增量打印（flush），到期前主动收尾汇总。"""
    script = render_job_script()
    assert "deadline" in script
    assert "flush=True" in script
    assert "summary" in script


# ---- 客户端行为（seam 假体）----


class _FakeExecution:
    def __init__(self, text: str = "", exit_code: int = 0) -> None:
        self.text = text
        self.exit_code = exit_code


def _install_seams(
    monkeypatch, *, create_failures: int = 0, stdout: str = "", exit_code: int = 0
) -> dict:
    calls: dict = {"created": 0, "written": [], "runs": [], "destroyed": 0}

    async def _create(**kwargs):
        calls["created"] += 1
        calls["policy"] = kwargs["network_policy"]
        if calls["created"] <= create_failures:
            raise RuntimeError("Egress sidecar container failed to start")
        return type("S", (), {"id": "sb1"})()

    async def _write(_sandbox, path, data):
        calls["written"].append((path, data))

    async def _run(_sandbox, command, *, timeout_s, workdir):
        calls["runs"].append((command, timeout_s, workdir))
        return _FakeExecution(stdout, exit_code)

    async def _destroy(_sandbox):
        calls["destroyed"] += 1

    monkeypatch.setattr(mod, "_create_sandbox", _create)
    monkeypatch.setattr(mod, "_write_file", _write)
    monkeypatch.setattr(mod, "_run_command", _run)
    monkeypatch.setattr(mod, "_destroy", _destroy)
    return calls


async def test_run_job_happy_path_writes_script_and_tasks_destroys(monkeypatch) -> None:
    stdout = json.dumps(
        {"pillow": "13.0.0", "items": [{"node_id": "n1", "status": "ok", "bytes": 5}]}
    )
    calls = _install_seams(monkeypatch, stdout=stdout)
    client = ImageSandboxClient(
        api_key="k", domain="127.0.0.1:8801", image="img:1", timeout_s=120
    )

    result = await client.run_job(
        [ImageJobItem(node_id="n1", ticket="T1")],
        relay_origin="http://host.docker.internal:8300",
        max_image_mb=10,
    )

    assert result.ok is True and result.outcomes[0].node_id == "n1"
    assert calls["created"] == 1 and calls["destroyed"] == 1  # finally 恒清理
    paths = {path for path, _data in calls["written"]}
    assert paths == {
        f"/root/workspace/{IMAGE_JOB_SCRIPT_NAME}",
        f"/root/workspace/{IMAGE_JOB_TASKS_NAME}",
    }
    tasks = next(data for path, data in calls["written"] if path.endswith(IMAGE_JOB_TASKS_NAME))
    assert "T1" in tasks  # 票据只经任务清单文件入沙箱
    assert calls["runs"][0][0].endswith(IMAGE_JOB_TASKS_NAME)


async def test_run_job_retries_create_once(monkeypatch) -> None:
    calls = _install_seams(
        monkeypatch, create_failures=1, stdout=json.dumps({"pillow": "", "items": []})
    )
    client = ImageSandboxClient(api_key="k", domain="d", image="i", timeout_s=60)
    await client.run_job(
        [ImageJobItem(node_id="n1", ticket="T1")],
        relay_origin="http://host.docker.internal:8300",
        max_image_mb=10,
    )
    assert calls["created"] == IMAGE_CREATE_ATTEMPTS == 2
    assert calls["destroyed"] == 1


async def test_run_job_create_exhausted_raises_unavailable(monkeypatch) -> None:
    _install_seams(monkeypatch, create_failures=5)
    client = ImageSandboxClient(api_key="k", domain="d", image="i", timeout_s=60)
    with pytest.raises(SandboxJobUnavailable):
        await client.run_job(
            [ImageJobItem(node_id="n1", ticket="T1")],
            relay_origin="http://host.docker.internal:8300",
            max_image_mb=10,
        )


async def test_run_job_timeout_exit_code_keeps_partial_results(monkeypatch) -> None:
    """P1-2/P2-1：真 SDK 超时形态 = `commands.run` 返回 `exit_code=-1` 不抛异常
    （code_exec.py:389-395 活体实证）——前 N 张 ok + 超时部分保留（不整批丢弃）。"""
    partial = "\n".join(
        [
            json.dumps({"node_id": "n1", "status": "ok", "bytes": 5, "ext": "png"}),
            json.dumps({"node_id": "n2", "status": "ok", "bytes": 6, "ext": "png"}),
            json.dumps({"summary": True, "pillow": "13.0.0", "processed": 2, "deadline_reached": True}),
        ]
    )
    calls = _install_seams(monkeypatch, stdout=partial, exit_code=-1)
    client = ImageSandboxClient(api_key="k", domain="d", image="i", timeout_s=60)
    result = await client.run_job(
        [
            ImageJobItem(node_id="n1", ticket="T1"),
            ImageJobItem(node_id="n2", ticket="T2"),
            ImageJobItem(node_id="n3", ticket="T3"),
        ],
        relay_origin="http://host.docker.internal:8300",
        max_image_mb=10,
    )
    # 前两张保留；未处理（n3）无 outcome → 调用方按缺失清单归失败
    assert {o.node_id for o in result.outcomes} == {"n1", "n2"}
    assert all(o.ok for o in result.outcomes)
    assert result.partial is True
    assert calls["destroyed"] == 1  # finally 恒清理


async def test_run_job_timeout_no_manifest_raises_unavailable(monkeypatch) -> None:
    """P1-2：exit_code=-1 且零清单（空 stdout）→ 作业不可用（不误读全绿）。"""
    _install_seams(monkeypatch, stdout="", exit_code=-1)
    client = ImageSandboxClient(api_key="k", domain="d", image="i", timeout_s=60)
    with pytest.raises(SandboxJobUnavailable):
        await client.run_job(
            [ImageJobItem(node_id="n1", ticket="T1")],
            relay_origin="http://host.docker.internal:8300",
            max_image_mb=10,
        )


async def test_run_job_pillow_fatal_raises_unavailable(monkeypatch) -> None:
    """安全 P2-2：脚本头部 Pillow 缺失/主版本不符 → sandbox_unavailable（fail-closed）。"""
    _install_seams(
        monkeypatch, stdout=json.dumps({"fatal": "pillow_missing", "items": []}), exit_code=0
    )
    client = ImageSandboxClient(api_key="k", domain="d", image="i", timeout_s=60)
    with pytest.raises(SandboxJobUnavailable):
        await client.run_job(
            [ImageJobItem(node_id="n1", ticket="T1")],
            relay_origin="http://host.docker.internal:8300",
            max_image_mb=10,
        )


async def test_run_job_empty_items_skips_sandbox(monkeypatch) -> None:
    calls = _install_seams(monkeypatch)
    client = ImageSandboxClient(api_key="k", domain="d", image="i", timeout_s=60)
    result = await client.run_job([], relay_origin="http://x", max_image_mb=10)
    assert result.ok is True and calls["created"] == 0


# ---- 全局哨兵（AST）----


def _app_sources() -> list[Path]:
    return sorted(_APP_DIR.rglob("*.py"))


def test_sentinel_code_exec_creation_keeps_deny_all() -> None:
    """② `code_exec._create_sandbox` 恒 deny-all：NetworkPolicy 仅一个调用点且
    `egress=None`（F4 边界不因图片管线削弱）。"""
    source = (_APP_DIR / "agent" / "tools" / "code_exec.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    policies = [
        call
        for call in calls
        if isinstance(call.func, ast.Attribute) and call.func.attr == "NetworkPolicy"
    ]
    assert len(policies) == 1, "code_exec 应恰一处 NetworkPolicy 构造（deny-all）"
    kwargs = {kw.arg: kw.value for kw in policies[0].keywords}
    assert isinstance(kwargs.get("default_action"), ast.Constant)
    assert kwargs["default_action"].value == "deny"
    assert isinstance(kwargs.get("egress"), ast.Constant)
    assert kwargs["egress"].value is None
    # 调用点无 egress 规则参数（放行只能经 image_sandbox 的显式策略）
    create_calls = [
        call
        for call in calls
        if isinstance(call.func, ast.Attribute) and call.func.attr == "create"
    ]
    for call in create_calls:
        names = {kw.arg for kw in call.keywords}
        assert "egress" not in names, "code_exec 创建调用不得携带 egress 规则"


def test_sentinel_image_sandbox_creation_passes_policy_only() -> None:
    """① 图片沙箱创建调用只经 `build_network_policy`（恰两规则；无自行拼规则调用）。"""
    source = (_APP_DIR / "rag" / "image_sandbox.py").read_text(encoding="utf-8")
    assert source.count("NetworkRule(") == 1
    tree = ast.parse(source)
    create_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "create"
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "Sandbox"
    ]
    assert len(create_calls) == 1
    kwargs = {kw.arg for kw in create_calls[0].keywords}
    assert "network_policy" in kwargs
    assert "egress" not in kwargs  # 规则只经策略对象，不散落


def test_sentinel_no_feishu_direct_media_or_store_calls_in_production() -> None:
    """③ 生产代码飞书素材获取仅 lease→临时 URL 一途（无直连下载/直存调用点复活）。"""
    offenders: list[str] = []
    for path in _app_sources():
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = ""
            if isinstance(func, ast.Attribute):
                name = func.attr
            elif isinstance(func, ast.Name):
                name = func.id
            if name in {"store_image_material", "download_media"}:
                offenders.append(f"{path}:{node.lineno}:{name}")
    # 允许面：feishu_client 自身定义（def 不是 Call；download_media 内部属定义面）。
    # 这里断言**调用点为零**——直连通道在本批彻底退场（lease 换 URL 是唯一素材通道）。
    assert offenders == [], f"生产代码出现直连素材调用点：{offenders}"


def test_sentinel_log_calls_never_pass_ticket_or_token_keywords() -> None:
    """④ 日志调用点参数名不含 ticket/token（票据/令牌零入日志）。"""
    forbidden = {"ticket", "token", "tenant_token", "access_token", "url"}
    targets = [
        _APP_DIR / "services" / "kb_image_service.py",
        _APP_DIR / "rag" / "image_sandbox.py",
        _APP_DIR / "rag" / "image_backfill.py",
        _APP_DIR / "api" / "internal" / "kb_image.py",
        _APP_DIR / "api" / "v1" / "kb_images.py",
        _APP_DIR / "core" / "middleware" / "logging.py",
    ]
    offenders: list[str] = []
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute):
                continue
            if func.attr not in {"info", "warning", "error", "success", "debug"}:
                continue
            for kw in node.keywords:
                if kw.arg and kw.arg.lower() in forbidden:
                    offenders.append(f"{path}:{node.lineno}:{kw.arg}")
    assert offenders == [], f"日志调用点出现敏感参数名：{offenders}"


def test_sentinel_request_log_path_redacted_for_ticket_prefix() -> None:
    """请求日志对 `/internal/kb-image/` 路径脱敏（日志零票据——R51）。"""
    from app.core.middleware.logging import _redact_path

    assert (
        _redact_path("/internal/kb-image/SECRET-TICKET/lease")
        == "/internal/kb-image/***/lease"
    )
    assert (
        _redact_path("/api/v1/kb/images/abc") == "/api/v1/kb/images/abc"
    )  # 用户面路径不动
