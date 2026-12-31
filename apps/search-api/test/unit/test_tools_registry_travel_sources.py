"""unit 层：registry travel 源行（fliggy 单工具 MCP 装载扩展位——批次 3 护栏集成轨）。

钉住的语义（契约溯源）：
- nacos-config.md §2 v1.77 `fliggy` 条目：transport=stdio、command_env=FLIGGY_MCP_COMMAND/
  args_env=FLIGGY_MCP_ARGS（wrapper 启动指针）、无 auth 字段=FLYAI_API_KEY 仅增强结果
  零配置可用（立项 §2.2/OQ-2）——凭证门=两启动指针在场（FLYAI_API_KEY 不作门）；
- fliggy.py 模块 docstring 钉死的 wrapper 侧 env 唯一可达通道：FLYAI_CLI_COMMAND/
  FLYAI_CLI_ARGS/FLYAI_API_KEY 三键须经 registry 子进程 env 白名单注入面显式声明
  （SEARXNG_URL 同族）；
- 调用上限机制（guards.py 裁定）：MCP 直载面经 `tool_interceptors` 挂
  ToolCallLimitInterceptor——acquire_travel_tool 透传装载；
- G3：存量单工具路径（search/read 双链）零改动——tool_interceptors 缺省 None =
  MultiServerMCPClient 构造形态逐字节不变。
"""

from typing import Any

import pytest

from app.agent.tools import registry as registry_module
from app.agent.tools.registry import (
    SearchChainUnavailable,
    ToolRegistry,
)

#: 单测假指针值（形态示意非真实凭证——真值只进 .env，单测零 .env 依赖）
_TEST_CMD = "python"
_TEST_ARGS = "-m app.agent.tools.travel.fliggy"
_TEST_CHILD_ENV_VALUE = "test-child-env-value"


def _patch_pointers(monkeypatch: pytest.MonkeyPatch, values: dict[str, str]) -> None:
    """指针解析假体（settings 单例/进程环境双渠道之上直接钉值——单测确定性）。"""
    monkeypatch.setattr(
        ToolRegistry, "_resolve_pointer", staticmethod(lambda name: values.get(name, ""))
    )


def _bind_fliggy(reg: ToolRegistry) -> None:
    reg.bind(
        {
            "servers": {
                "fliggy": {
                    "enabled": True,
                    "role": "travel_booking",
                    "transport": "stdio",
                    "command_env": "FLIGGY_MCP_COMMAND",
                    "args_env": "FLIGGY_MCP_ARGS",
                    "timeout_s": 30,
                    "circuit": {"failure_threshold": 3, "cooldown_s": 60},
                }
            }
        }
    )


class TestFliggyCredentialGate:
    def test_pointers_registered(self) -> None:
        assert registry_module._SOURCE_ENV_POINTERS["fliggy"] == (
            "FLIGGY_MCP_COMMAND",
            "FLIGGY_MCP_ARGS",
        )

    def test_extra_child_env_whitelist_registered(self) -> None:
        # wrapper 侧 env 契约（fliggy.py docstring 钉死）：FLYAI_CLI_*/FLYAI_API_KEY
        # 须显式声明才可达（SEARXNG_URL 同族）
        assert registry_module._SOURCE_EXTRA_CHILD_ENV["fliggy"] == (
            "FLYAI_CLI_COMMAND",
            "FLYAI_CLI_ARGS",
            "FLYAI_API_KEY",
        )

    def test_credential_ready_requires_both_pointers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        reg = ToolRegistry()
        _bind_fliggy(reg)
        _patch_pointers(monkeypatch, {"FLIGGY_MCP_COMMAND": _TEST_CMD})
        assert reg.credential_ready("fliggy") is False  # args 指针缺失
        _patch_pointers(monkeypatch, {"FLIGGY_MCP_COMMAND": _TEST_CMD, "FLIGGY_MCP_ARGS": _TEST_ARGS})
        assert reg.credential_ready("fliggy") is True

    def test_credential_ready_flyai_key_not_a_gate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # FLYAI_API_KEY 仅增强结果、零配置可用（立项 §2.2/OQ-2）——不作凭证门
        reg = ToolRegistry()
        _bind_fliggy(reg)
        _patch_pointers(monkeypatch, {"FLIGGY_MCP_COMMAND": _TEST_CMD, "FLIGGY_MCP_ARGS": _TEST_ARGS})
        assert reg.credential_ready("fliggy") is True  # FLYAI_API_KEY 缺席仍就绪


class _FakeMCPClient:
    """MultiServerMCPClient 假体：记录构造 kwargs + get_tools 返回具名假工具。"""

    instances: list["_FakeMCPClient"] = []

    def __init__(self, connections: Any, **kwargs: Any) -> None:
        self.connections = connections
        self.kwargs = kwargs
        source = next(iter(connections), "unknown")
        self.tools = [
            type("T", (), {"name": f"{source}_search", "ainvoke": None})(),
        ]
        _FakeMCPClient.instances.append(self)

    async def get_tools(self) -> list[Any]:
        return self.tools


@pytest.fixture()
def fake_client(monkeypatch: pytest.MonkeyPatch) -> type[_FakeMCPClient]:
    _FakeMCPClient.instances = []
    monkeypatch.setattr(registry_module, "MultiServerMCPClient", _FakeMCPClient)
    return _FakeMCPClient


class TestAcquireTravelTool:
    async def test_loads_with_interceptors_passthrough(
        self, monkeypatch: pytest.MonkeyPatch, fake_client: type[_FakeMCPClient]
    ) -> None:
        _patch_pointers(monkeypatch, {"FLIGGY_MCP_COMMAND": _TEST_CMD, "FLIGGY_MCP_ARGS": _TEST_ARGS})
        reg = ToolRegistry()
        _bind_fliggy(reg)
        interceptor = object()
        tool = await reg.acquire_travel_tool("fliggy", tool_interceptors=[interceptor])
        assert getattr(tool, "name") == "fliggy_search"
        client = fake_client.instances[0]
        assert client.kwargs.get("tool_interceptors") == [interceptor]  # 透传装载
        # stdio 连接形态（契约 §2 fliggy 条目：command/args 指针）
        conn = client.connections["fliggy"]
        assert conn["transport"] == "stdio"
        assert conn["command"] == _TEST_CMD
        assert conn["args"] == ["-m", "app.agent.tools.travel.fliggy"]

    async def test_extra_child_env_injected(
        self, monkeypatch: pytest.MonkeyPatch, fake_client: type[_FakeMCPClient]
    ) -> None:
        _patch_pointers(
            monkeypatch,
            {
                "FLIGGY_MCP_COMMAND": _TEST_CMD,
                "FLIGGY_MCP_ARGS": "-m x",
                "FLYAI_CLI_COMMAND": "npx",
                "FLYAI_CLI_ARGS": "-y @fly-ai/flyai-cli",
                "FLYAI_API_KEY": _TEST_CHILD_ENV_VALUE,
            },
        )
        reg = ToolRegistry()
        _bind_fliggy(reg)
        await reg.acquire_travel_tool("fliggy")
        conn = fake_client.instances[0].connections["fliggy"]
        assert conn["env"]["FLYAI_CLI_COMMAND"] == "npx"
        assert conn["env"]["FLYAI_CLI_ARGS"] == "-y @fly-ai/flyai-cli"
        assert conn["env"]["FLYAI_API_KEY"] == _TEST_CHILD_ENV_VALUE

    async def test_credential_missing_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_pointers(monkeypatch, {"FLIGGY_MCP_COMMAND": _TEST_CMD})  # args 缺失
        reg = ToolRegistry()
        _bind_fliggy(reg)
        with pytest.raises(SearchChainUnavailable):
            await reg.acquire_travel_tool("fliggy")

    async def test_non_travel_source_rejected(self) -> None:
        reg = ToolRegistry()
        with pytest.raises(SearchChainUnavailable):
            await reg.acquire_travel_tool("tavily")  # 搜索链源不经本扩展位
        with pytest.raises(SearchChainUnavailable):
            await reg.acquire_travel_tool("amap")  # amap 走 acquire_tool_family 族装载

    async def test_unbound_entry_rejected(self) -> None:
        reg = ToolRegistry()  # 未 bind fliggy 条目
        with pytest.raises(SearchChainUnavailable):
            await reg.acquire_travel_tool("fliggy")

    async def test_cached_by_fingerprint(
        self, monkeypatch: pytest.MonkeyPatch, fake_client: type[_FakeMCPClient]
    ) -> None:
        _patch_pointers(monkeypatch, {"FLIGGY_MCP_COMMAND": _TEST_CMD, "FLIGGY_MCP_ARGS": _TEST_ARGS})
        reg = ToolRegistry()
        _bind_fliggy(reg)
        first = await reg.acquire_travel_tool("fliggy")
        second = await reg.acquire_travel_tool("fliggy")
        assert first is second
        assert len(fake_client.instances) == 1  # 指纹缓存复用（装载一次）


class TestSingleToolPathG3:
    """G3：存量单工具路径零改动（tool_interceptors 缺省=kwarg 根本不出现在构造
    调用面——比「传 None」更强的逐字节锚；存量假体构造签名不受扰）。"""

    async def test_acquire_tool_default_no_interceptor_drift(
        self, monkeypatch: pytest.MonkeyPatch, fake_client: type[_FakeMCPClient]
    ) -> None:
        reg = ToolRegistry()
        reg.bind(
            {
                "servers": {
                    "tavily": {"enabled": True, "transport": "http", "url_env": "MCP_TAVILY_URL"}
                }
            }
        )
        monkeypatch.setattr(ToolRegistry, "_resolve_pointer", staticmethod(lambda name: "https://t.example"))
        await reg._acquire_tool("tavily")
        assert "tool_interceptors" not in fake_client.instances[0].kwargs  # kwarg 缺席=构造面逐字节

    async def test_acquire_travel_tool_passes_interceptor_kwarg(
        self, monkeypatch: pytest.MonkeyPatch, fake_client: type[_FakeMCPClient]
    ) -> None:
        _patch_pointers(monkeypatch, {"FLIGGY_MCP_COMMAND": _TEST_CMD, "FLIGGY_MCP_ARGS": _TEST_ARGS})
        reg = ToolRegistry()
        _bind_fliggy(reg)
        interceptor = object()
        await reg.acquire_travel_tool("fliggy", tool_interceptors=[interceptor])
        assert fake_client.instances[0].kwargs.get("tool_interceptors") == [interceptor]
