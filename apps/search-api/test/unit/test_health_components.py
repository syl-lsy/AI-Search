"""unit：/health/ready components.sandbox 状态标注（M4 批次 1 段 2——评审修复轮
F8：enabled 路径断言补齐；disabled 缺省路径=冻结契约逐字节）。

零网络：四探针函数全 monkeypatch 为即时 ok——本测只压 sandbox 标注映射面
（settings.enabled → components["sandbox"]），不触真实依赖。

**环境无关化（2026-11-30 门禁第 1 轮实锤改造）**：两路径断言均经 setenv
`SANDBOX_ENABLED` + **重新实例化 SandboxSettings** + 顶替 `app.core.config
.sandbox_settings`（health_ready :164 惰性局部 import 在调用时读模块属性，顶替
即生效）——pydantic-settings 环境变量优先级高于 `.env` 文件，setenv 显式钉住
两路径读法，**不依赖 `.env` 现值**（用户翻键 SANDBOX_ENABLED=true 后原「缺省
disabled」断言即红：单例 import 期读 .env，环境态泄进测试期望）。
"""

import json

import pytest

from app.api.v1 import health as health_module
from app.core.config import SandboxSettings


@pytest.fixture
def _probes_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _ok() -> str:
        return health_module._STATUS_OK

    monkeypatch.setattr(health_module, "_probe_db", _ok)
    monkeypatch.setattr(health_module, "_probe_nacos", _ok)
    monkeypatch.setattr(health_module, "_probe_minio", _ok)
    monkeypatch.setattr(health_module, "_probe_litellm", _ok)


def _fresh_sandbox(monkeypatch: pytest.MonkeyPatch, env_value: str) -> SandboxSettings:
    """显式 env 控制的 sandbox settings：setenv → 重实例化 → 顶替模块级单例。

    env var 优先级高于 .env 文件（pydantic-settings 语义）——"false"/"true" 两
    路径读法被 setenv 钉死，与 .env 现值（用户态可翻转）解耦。
    """
    monkeypatch.setenv("SANDBOX_ENABLED", env_value)
    fresh = SandboxSettings()
    monkeypatch.setattr("app.core.config.sandbox_settings", fresh)
    return fresh


def _sandbox_component(body: bytes) -> str:
    return json.loads(body)["components"]["sandbox"]


@pytest.mark.asyncio
async def test_ready_sandbox_disabled_by_default(
    _probes_ok, monkeypatch: pytest.MonkeyPatch
) -> None:
    """门关路径（SANDBOX_ENABLED=false）→ components.sandbox="disabled"——冻结契约
    api.md §1.2 v1.10 逐字节形态（非探活项、不参与 503 判定）。"""
    fresh = _fresh_sandbox(monkeypatch, "false")
    assert fresh.enabled is False
    response = await health_module.health_ready()
    assert response.status_code == 200
    assert _sandbox_component(response.body) == "disabled"


@pytest.mark.asyncio
async def test_ready_sandbox_enabled_when_gate_on(
    _probes_ok, monkeypatch: pytest.MonkeyPatch
) -> None:
    """连接总闸开启（SANDBOX_ENABLED=true）→ components.sandbox="enabled"；
    仍不参与 503 判定（整体 200——「非探活项」语义保持）。"""
    fresh = _fresh_sandbox(monkeypatch, "true")
    assert fresh.enabled is True
    response = await health_module.health_ready()
    assert response.status_code == 200
    assert _sandbox_component(response.body) == "enabled"
