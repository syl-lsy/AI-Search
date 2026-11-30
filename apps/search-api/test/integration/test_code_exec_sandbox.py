"""integration：OpenSandbox 执行链真 :8801（M4 批次 1 段 1——REQ-023 活体面）。

真链路：凭证 .env.test 优先 → .env 回落（沿 scripts/infra_smoke/sandbox_smoke.py:34
读 .env 先例——S0 落地时该键的宿主即仓库根 .env；两处皆缺/占位 → 模块级 skip 不让
命令红掉）→ GET /health 鉴权探（消费面）→ SandboxCodeClient.run_code 全链（create→
脚本写入→执行→产物收割落临时目录→destroy）→ server 侧命令超时分类。**临时沙箱
容器用例自清理**（client finally destroy + docker 容器总数前后差集断言）；收割产物
落 pytest tmp_path（自动清理，不触真实 ./data/sandbox）。密钥零打印零回显。
"""
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[4]

_CRED_KEYS = ("OPEN_SANDBOX_API_KEY", "SANDBOX_API_BASE_URL", "SANDBOX_IMAGE")


def _sandbox_creds() -> dict[str, str]:
    """凭证解析：.env.test 优先 → .env 回落。零值打印；缺/占位 → skip。"""
    values: dict[str, str] = {}
    for env_file in (REPO_ROOT / ".env.test", REPO_ROOT / ".env"):
        if env_file.exists():
            for key, value in dotenv_values(env_file).items():
                if key in _CRED_KEYS and value:
                    values.setdefault(key, value)
    key = values.get("OPEN_SANDBOX_API_KEY", "")
    if not key or key.startswith("<"):
        pytest.skip("OPEN_SANDBOX_API_KEY 未就位（.env.test/.env 均缺或占位）——真沙箱链路 skip")
    values.setdefault("SANDBOX_API_BASE_URL", "http://127.0.0.1:8801")
    values.setdefault("SANDBOX_IMAGE", "opensandbox-python-node:1.0")
    return values


def _sdk_or_skip() -> None:
    try:
        import opensandbox  # noqa: F401 —— 可导入性门（依赖未装则 skip，不红）
    except ImportError:
        pytest.skip("opensandbox SDK 未安装（pyproject 依赖未同步）")


def _container_count() -> int:
    out = subprocess.run(
        ["docker", "ps", "-a", "--format", "{{.ID}}"],
        capture_output=True, text=True, timeout=15,
    )
    return len([line for line in out.stdout.splitlines() if line.strip()])


def _domain_of(base_url: str) -> str:
    """http://127.0.0.1:8801 → 127.0.0.1:8801（ConnectionConfig.domain 形态）。"""
    return urlsplit(base_url).netloc or base_url


HAPPY_ROUND_SCRIPT = "\n".join([
    "import pathlib",
    "pathlib.Path('/root/workspace/out/trend.png').write_bytes(b'PNGDATA-BYTES')",
    "print('round-ok')",
])
TIMEOUT_SCRIPT = "import time; time.sleep(20)\n"
THREAD_ID = "7d2f0a1e-1111-2222-3333-444455556666"
TURN_ID = "c31b9d74-abcd-0000-1111-222233334444"


@pytest.mark.asyncio
async def test_health_probe_with_api_key() -> None:
    """GET /health 带 X-API-Key → 200（消费面探测；不开沙箱零容器创建）。"""
    creds = _sandbox_creds()
    import httpx

    response = await httpx.AsyncClient(
        base_url=creds["SANDBOX_API_BASE_URL"],
        timeout=10,
        headers={"X-API-Key": creds["OPEN_SANDBOX_API_KEY"]},
    ).get("/health")
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_full_round_create_run_harvest_destroy(tmp_path: Path) -> None:
    """全链：create→脚本写入→执行→收割落 tmp 目录→destroy 零容器残留。"""
    _sdk_or_skip()
    creds = _sandbox_creds()
    from app.agent.tools.code_exec import SandboxCodeClient

    client = SandboxCodeClient(
        api_key=creds["OPEN_SANDBOX_API_KEY"],
        domain=_domain_of(creds["SANDBOX_API_BASE_URL"]),
        artifacts_dir=str(tmp_path / "sandbox"),
        image=creds["SANDBOX_IMAGE"],
    )
    before = _container_count()
    result = None
    try:
        result = await client.run_code(
            code=HAPPY_ROUND_SCRIPT,
            thread_id=THREAD_ID,
            turn_id=TURN_ID,
            timeout_s=30.0,
            cpu_limit=1.0,
            mem_limit_mb=512,
        )
    finally:
        after = _container_count()
        assert after <= before, f"容器泄漏：执行前 {before} → 执行后 {after}（自清理失败）"

    assert result.ok is True, f"stdout={result.stdout[:200]} failures={result.failures}"
    assert result.exit_code == 0
    assert "round-ok" in result.stdout
    assert len(result.artifacts) == 1
    art = result.artifacts[0]
    assert art.filename == "artifacts/trend.png"
    assert art.rel_path == (
        "threads/7d2f0a1e-1111-2222-3333-444455556666/artifacts/turnc31b9d74/trend.png"
    )
    assert art.size_bytes == len(b"PNGDATA-BYTES")
    assert art.content_type == "image/png"
    host_file = (
        tmp_path / "sandbox" / "threads" / THREAD_ID / "artifacts" / "turnc31b9d74" / "trend.png"
    )
    assert host_file.is_file() and host_file.read_bytes() == b"PNGDATA-BYTES"


@pytest.mark.asyncio
async def test_nonzero_exit_is_script_failure_not_timeout_and_harvests_partial(
    tmp_path: Path,
) -> None:
    """活体回归（M4 A11 真轮形态）：脚本非零退出（exit=3，已落部分产物）→
    ok=False、**不**抛超时、部分产物照常收割、stderr 头部可取。"""
    _sdk_or_skip()
    creds = _sandbox_creds()
    from app.agent.tools.code_exec import SandboxCodeClient

    client = SandboxCodeClient(
        api_key=creds["OPEN_SANDBOX_API_KEY"],
        domain=_domain_of(creds["SANDBOX_API_BASE_URL"]),
        artifacts_dir=str(tmp_path / "sandbox"),
        image=creds["SANDBOX_IMAGE"],
    )
    before = _container_count()
    script = "\n".join([
        "import pathlib, sys",
        "pathlib.Path('/root/workspace/out/partial.txt').write_text('ok')",
        "print('partial written')",
        "sys.stderr.write('boom-marker\\n')",
        "raise SystemExit(3)",
    ])
    try:
        result = await client.run_code(
            code=script, thread_id=THREAD_ID, turn_id=TURN_ID,
            timeout_s=30.0, cpu_limit=1.0, mem_limit_mb=512,
        )
    finally:
        after = _container_count()
        assert after <= before, f"容器泄漏：{before}→{after}"
    assert result.ok is False and result.exit_code == 3
    assert [a.filename for a in result.artifacts] == ["artifacts/partial.txt"]
    assert "boom-marker" in result.stderr


@pytest.mark.asyncio
async def test_command_timeout_classified_as_timeout_error(tmp_path: Path) -> None:
    """server 侧超时（活体实证形态 exit_code=-1 + CommandExecError）→ CodeExecutionTimeoutError。"""
    _sdk_or_skip()
    creds = _sandbox_creds()
    from app.agent.tools.code_exec import CodeExecutionTimeoutError, SandboxCodeClient

    client = SandboxCodeClient(
        api_key=creds["OPEN_SANDBOX_API_KEY"],
        domain=_domain_of(creds["SANDBOX_API_BASE_URL"]),
        artifacts_dir=str(tmp_path / "sandbox"),
        image=creds["SANDBOX_IMAGE"],
    )
    before = _container_count()
    try:
        with pytest.raises(CodeExecutionTimeoutError):
            await client.run_code(
                code=TIMEOUT_SCRIPT,
                thread_id=THREAD_ID,
                turn_id=TURN_ID,
                timeout_s=3.0,
                cpu_limit=1.0,
                mem_limit_mb=512,
            )
    finally:
        after = _container_count()
        assert after <= before, f"容器泄漏：超时路径自清理失败（{before}→执行后 {after}）"
