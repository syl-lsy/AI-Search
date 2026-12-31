"""unit 层：ToolRegistry 多工具源族扩展位（travel 批次 3——一源多工具装载）。

钉住的语义：
- `acquire_tool_family(source)`：多工具源族装载（amap 15 工具按三用途白名单子集
  7 工具暴露），缓存/指纹/凭证门与单工具 `_acquire_tool` 同型（扩展现有类与装载
  路径不另起炉灶）；装载本体委托 tools/travel/amap.load_amap_family（四约束在彼处，
  registry 惰性 import 防环）。
- **G3**：现存单工具源（搜索/读取链）路径零改动——`_EXPECTED_TOOL_NAMES`、
  `_acquire_tool`、SEARCH_SOURCE_NAMES/READ_SOURCE_NAMES 逐字节不动；travel 族源
  不混入 fast 搜索面。
- `credential_ready("amap")`：URL 指针双渠道（settings 单例 → 进程环境回落）；
  key（auth=AMAP_WEB_KEY）为密钥类**只信 settings 单例**（tavily/bocha 同门——
  密钥语义不进进程环境；装载门窄于解析面=有意安全方向）。
- timeout 消费：条目 `timeout_s` 键（per-source 既有键形态）→ 装载包络取值；
  键缺失回落 amap.DEFAULT_AMAP_TIMEOUT_S=30（契约 §2 钉值——盘点验收 P2 修复轮
  对齐，首跑 12 漂移清偿）。

全 mock 零网络（fake loader/fake client；真链联调归 integration，凭证缺失 skip）。
"""

from typing import Any

import pytest

from app.agent.tools.registry import (
    READ_SOURCE_NAMES,
    SEARCH_SOURCE_NAMES,
    TOOL_FAMILY_SOURCES,
    SearchChainUnavailable,
    ToolRegistry,
)
from app.agent.tools.travel.amap import (
    AMAP_EXPOSED_TOOLS,
    DEFAULT_AMAP_TIMEOUT_S,
    AMAP_SOURCE,
)

AMAP_DATA_ID_ENTRY_TIMEOUT_S = 30  # defaults.py 种子值（契约 §2 钉值——P2 修复轮对齐）


def _amap_entry(timeout_s: int = AMAP_DATA_ID_ENTRY_TIMEOUT_S) -> dict[str, Any]:
    return {
        "enabled": True,
        "role": "travel_geo",
        "transport": "http",
        "url_env": "AMAP_MCP_URL",
        "auth": "AMAP_WEB_KEY",
        "timeout_s": timeout_s,
        "circuit": {"failure_threshold": 3, "cooldown_s": 60},
    }


class _FakeTool:
    def __init__(self, name: str) -> None:
        self.name = name


class _FamilyRegistry(ToolRegistry):
    """registry 假体：credential_ready 按 amap 门可控（其余源走真实实现）。"""

    def __init__(self, *, ready: bool = True) -> None:
        super().__init__()
        self._ready = ready

    def credential_ready(self, server: str) -> bool:
        if server == "amap":
            return self._ready
        return super().credential_ready(server)


def _install_fake_loader(monkeypatch: pytest.MonkeyPatch, family: dict[str, Any] | None = None):
    """装载假体注入（registry 惰性 import 在调用时读模块属性——patch 模块属性生效）。"""
    calls: list[dict[str, Any]] = []
    tools = family if family is not None else {name: _FakeTool(name) for name in AMAP_EXPOSED_TOOLS}

    async def fake_loader(entry, *, resolve_pointer, timeout_s):
        calls.append({"entry": dict(entry), "timeout_s": timeout_s})
        return object(), dict(tools)

    monkeypatch.setattr("app.agent.tools.travel.amap.load_amap_family", fake_loader)
    return calls


class TestAcquireToolFamily:
    async def test_delegates_loader_and_returns_whitelisted_family(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """装载委托 amap.load_amap_family：返回白名单子集 family dict。"""
        registry = _FamilyRegistry()
        registry.bind({"servers": {"amap": _amap_entry()}})
        calls = _install_fake_loader(monkeypatch)

        family = await registry.acquire_tool_family("amap")

        assert set(family) == set(AMAP_EXPOSED_TOOLS)
        assert len(calls) == 1
        assert calls[0]["entry"]["url_env"] == "AMAP_MCP_URL"
        assert calls[0]["timeout_s"] == AMAP_DATA_ID_ENTRY_TIMEOUT_S  # 条目 timeout_s 消费

    async def test_cache_hit_by_fingerprint(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同指纹缓存命中：二次获取零重装载（nacos-config §2 装载时机——连接复用）。"""
        registry = _FamilyRegistry()
        registry.bind({"servers": {"amap": _amap_entry()}})
        calls = _install_fake_loader(monkeypatch)

        first = await registry.acquire_tool_family("amap")
        second = await registry.acquire_tool_family("amap")

        assert len(calls) == 1
        assert first is second

    async def test_entry_change_triggers_reload(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """条目指纹变更（热更 timeout_s 等）→ 下一轮获取重装载（指纹惰性重建语义）。"""
        registry = _FamilyRegistry()
        registry.bind({"servers": {"amap": _amap_entry()}})
        calls = _install_fake_loader(monkeypatch)
        await registry.acquire_tool_family("amap")

        registry.bind({"servers": {"amap": _amap_entry(timeout_s=15)}})
        await registry.acquire_tool_family("amap")

        assert len(calls) == 2
        assert calls[1]["timeout_s"] == 15

    async def test_missing_timeout_s_key_falls_back_to_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """条目缺 timeout_s 键 → 回落 amap.DEFAULT_AMAP_TIMEOUT_S=30（灰度安全缺省，
        ≡ 契约 §2 钉值——盘点验收 P2 修复轮对齐）。"""
        registry = _FamilyRegistry()
        entry = _amap_entry()
        entry.pop("timeout_s")
        registry.bind({"servers": {"amap": entry}})
        calls = _install_fake_loader(monkeypatch)

        await registry.acquire_tool_family("amap")

        assert calls[0]["timeout_s"] == DEFAULT_AMAP_TIMEOUT_S == 30.0

    async def test_non_family_source_rejected(self) -> None:
        """单工具源（tavily）不在源族白名单 → SearchChainUnavailable（单工具路径不受扰）。"""
        registry = _FamilyRegistry()
        with pytest.raises(SearchChainUnavailable):
            await registry.acquire_tool_family("tavily")

    async def test_credential_gate_blocks_load_before_loader(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """凭证门（credential_ready false）→ SearchChainUnavailable 且零装载调用。"""
        registry = _FamilyRegistry(ready=False)
        registry.bind({"servers": {"amap": _amap_entry()}})
        calls = _install_fake_loader(monkeypatch)

        with pytest.raises(SearchChainUnavailable):
            await registry.acquire_tool_family("amap")

        assert calls == []

    async def test_unbound_entry_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """条目绑定门前置（残余 #1）：mcp 快照缺 amap 条目 → SearchChainUnavailable
        且零装载（对齐 acquire_travel_tool 防御面——credential_ready 在未 bind 时
        可能凭 .env 指针为真，不能掩盖快照缺条目）。"""
        registry = _FamilyRegistry(ready=True)  # 凭证门为真也不得越过条目门
        calls = _install_fake_loader(monkeypatch)

        with pytest.raises(SearchChainUnavailable):
            await registry.acquire_tool_family("amap")

        assert calls == []

    async def test_non_numeric_timeout_s_falls_back_to_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """timeout_s 非法值（残余 #2）：TypeError/ValueError → 回落
        DEFAULT_AMAP_TIMEOUT_S（对齐 toolkit _entry_timeout 防御；不得抛裸异常）。"""
        registry = _FamilyRegistry()
        entry = _amap_entry()
        entry["timeout_s"] = "not-a-number"
        registry.bind({"servers": {"amap": entry}})
        calls = _install_fake_loader(monkeypatch)

        await registry.acquire_tool_family("amap")

        assert calls[0]["timeout_s"] == DEFAULT_AMAP_TIMEOUT_S == 30.0

    async def test_none_timeout_s_falls_back_to_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """timeout_s=None（显式 null）同非法形态 → 回落缺省（float(None) TypeError）。"""
        registry = _FamilyRegistry()
        entry = _amap_entry()
        entry["timeout_s"] = None
        registry.bind({"servers": {"amap": entry}})
        calls = _install_fake_loader(monkeypatch)

        await registry.acquire_tool_family("amap")

        assert calls[0]["timeout_s"] == DEFAULT_AMAP_TIMEOUT_S == 30.0


class TestCredentialReadyAmap:
    """credential_ready("amap") 真实实现（纯 ToolRegistry——不经 _FamilyRegistry 覆写）。"""

    def _patch_settings(self, monkeypatch: pytest.MonkeyPatch, **fields: str) -> None:
        from app.core import config as config_module
        from app.core.config import McpCredentialSettings

        monkeypatch.setattr(
            config_module,
            "mcp_settings",
            McpCredentialSettings(_env_file=None, **fields),
        )

    def test_ready_when_settings_url_and_key_present(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """settings 单例双值在场 → ready（.env + make dev 标准形态）。"""
        self._patch_settings(
            monkeypatch,
            amap_mcp_url="https://mcp.amap.com/mcp",
            amap_web_key="K",
        )
        registry = ToolRegistry()
        registry.bind({"servers": {"amap": _amap_entry()}})
        assert registry.credential_ready("amap") is True

    def test_ready_when_url_falls_back_to_process_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """URL 指针类：settings 空值 → 进程环境回落（部署/compose 注入形态，双渠道）。"""
        self._patch_settings(monkeypatch, amap_web_key="K")
        monkeypatch.setenv("AMAP_MCP_URL", "https://mcp.amap.com/mcp")
        assert ToolRegistry().credential_ready("amap") is True

    def test_key_reads_settings_only_not_process_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """key 密钥类只信 settings 单例（settings 桩对象承载——进程环境有值也不作为
        key 渠道；_resolve_pointer 的 env 回落仅适用 URL 指针类，窄门=tavily/bocha 同门）。

        桩对象形态的原因：真实 McpCredentialSettings 构造时 pydantic-settings 会把
        os.environ 同名变量自动馈入字段（进程环境即 settings 渠道之一），无法构造
        「字段空+环境有值」形态——settings-only 语义以桩对象机械钉死。
        """
        from types import SimpleNamespace

        from app.core import config as config_module
        from pydantic import SecretStr

        monkeypatch.setattr(
            config_module,
            "mcp_settings",
            SimpleNamespace(amap_web_key=SecretStr("")),  # 字段空、且无 env 回落路径
        )
        monkeypatch.setenv("AMAP_WEB_KEY", "K")  # 进程环境有值——不作为 key 渠道
        registry = ToolRegistry()
        assert registry.credential_ready("amap") is False

    def test_not_ready_when_url_and_key_unconfigured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """两指针全缺席（settings 空默认 + 进程环境空）→ False（未配置态不装载）。"""
        self._patch_settings(monkeypatch)
        monkeypatch.delenv("AMAP_MCP_URL", raising=False)
        monkeypatch.delenv("AMAP_WEB_KEY", raising=False)
        assert ToolRegistry().credential_ready("amap") is False

    def test_not_ready_when_key_settings_empty_and_env_cleared(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """URL 在场、key 缺席 → False（装载需双指针齐备）。"""
        self._patch_settings(monkeypatch, amap_mcp_url="https://mcp.amap.com/mcp")
        monkeypatch.delenv("AMAP_WEB_KEY", raising=False)
        assert ToolRegistry().credential_ready("amap") is False


class TestAcquireTravelToolInterceptorRebind:
    """双评 P1 修复轮：acquire_travel_tool 指纹缓存命中面 interceptor budget 重绑。

    缺陷（评审已复现实证）：缓存命中忽略 tool_interceptors——第二消费者发放携带
    新 budget interceptor 被丢弃，MCP 直载面仍挂首装旧 budget：旧 budget 跨轮累积
    达 limit=10 后对所有后续消费者永久短路、新 budget 恒 0 计数（nacos-config §3
    tool_limits「每工具每专家轮内计数」契约语义失效）。修复=首装 interceptor 列表
    进 registry 存储、缓存命中按位 rebind_from（duck-typed——registry 不 import
    travel 面）。"""

    @staticmethod
    def _install_fake_client(monkeypatch: pytest.MonkeyPatch, calls: list[Any]):
        class _FakeClient:
            instances: list[Any] = []

            def __init__(self, connections: Any, *, tool_interceptors: list[Any] | None = None) -> None:
                self.connections = connections
                self.tool_interceptors = tool_interceptors
                type(self).instances.append(self)

            async def get_tools(self) -> list[Any]:
                calls.append(list(self.tool_interceptors or []))
                return [_FakeTool("fliggy_search")]

        monkeypatch.setattr("app.agent.tools.registry.MultiServerMCPClient", _FakeClient)
        return _FakeClient

    async def test_rebind_on_cache_hit_and_store_on_load(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        registry = _FamilyRegistry()
        registry.bind({"servers": {"fliggy": {
            "enabled": True, "role": "travel_booking", "transport": "stdio",
            "command_env": "FLIGGY_MCP_COMMAND", "args_env": "FLIGGY_MCP_ARGS",
            "timeout_s": 30, "circuit": {"failure_threshold": 3, "cooldown_s": 60},
        }}})
        monkeypatch.setenv("FLIGGY_MCP_COMMAND", "fake-flyai-cli")
        monkeypatch.setenv("FLIGGY_MCP_ARGS", "--stdio")
        calls: list[Any] = []
        self._install_fake_client(monkeypatch, calls)

        from app.agent.tools.travel import guards

        budget_a = guards.ToolCallBudget({"fliggy_search": 2})
        interceptor_a = guards.ToolCallLimitInterceptor(budget_a)
        tool_a = await registry.acquire_travel_tool("fliggy", tool_interceptors=[interceptor_a])
        assert registry._travel_interceptors["fliggy"] == [interceptor_a]  # noqa: SLF001
        assert calls and calls[0] == [interceptor_a]  # 首装携带 interceptor 构造

        budget_b = guards.ToolCallBudget({"fliggy_search": 5})
        interceptor_b = guards.ToolCallLimitInterceptor(budget_b)
        tool_b = await registry.acquire_travel_tool("fliggy", tool_interceptors=[interceptor_b])
        assert tool_b is tool_a  # 指纹缓存命中（连接复用语义不动）
        assert len(calls) == 1  # 零重装载
        assert interceptor_a.budget is budget_b  # 重绑生效（红：仍指 budget_a）
        assert registry._travel_interceptors["fliggy"] == [interceptor_a]  # noqa: SLF001
        assert calls[0] == [interceptor_a]  # 首装构造面逐字节不动

    async def test_none_interceptor_reload_preserves_stored_instance(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """残余 #3 窄缝：缓存未命中且本次不带 interceptor（None）时不得把已存首装
        实例置空——否则后续带 interceptor 的缓存命中无法 rebind。"""
        registry = _FamilyRegistry()
        entry_v1 = {
            "enabled": True, "role": "travel_booking", "transport": "stdio",
            "command_env": "FLIGGY_MCP_COMMAND", "args_env": "FLIGGY_MCP_ARGS",
            "timeout_s": 30, "circuit": {"failure_threshold": 3, "cooldown_s": 60},
        }
        registry.bind({"servers": {"fliggy": entry_v1}})
        monkeypatch.setenv("FLIGGY_MCP_COMMAND", "fake-flyai-cli")
        monkeypatch.setenv("FLIGGY_MCP_ARGS", "--stdio")
        calls: list[Any] = []
        self._install_fake_client(monkeypatch, calls)

        from app.agent.tools.travel import guards

        budget_a = guards.ToolCallBudget({"fliggy_search": 2})
        interceptor_a = guards.ToolCallLimitInterceptor(budget_a)
        await registry.acquire_travel_tool("fliggy", tool_interceptors=[interceptor_a])
        assert registry._travel_interceptors["fliggy"] == [interceptor_a]  # noqa: SLF001

        # 条目指纹变更 → 重装载；本次不带 interceptor（None）——存储不得被置空
        entry_v2 = dict(entry_v1, timeout_s=15)
        registry.bind({"servers": {"fliggy": entry_v2}})
        await registry.acquire_travel_tool("fliggy")
        assert len(calls) == 2  # 重装载发生
        assert calls[1] == []  # 本次构造不带 interceptor（G3 形态）
        assert registry._travel_interceptors["fliggy"] == [interceptor_a]  # noqa: SLF001

        # 后续带 interceptor 的缓存命中：存储仍在 → rebind 生效
        budget_b = guards.ToolCallBudget({"fliggy_search": 5})
        interceptor_b = guards.ToolCallLimitInterceptor(budget_b)
        await registry.acquire_travel_tool("fliggy", tool_interceptors=[interceptor_b])
        assert len(calls) == 2  # 指纹缓存命中，零重装载
        assert interceptor_a.budget is budget_b

    async def test_no_interceptor_then_with_interceptor_sequence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """残余 #3「先无后有 interceptor」序列：首装未带 interceptor 时无已装实例可
        重绑（存储保持为空，不虚存未装实例）；后续调用不抛错、复用缓存工具。"""
        registry = _FamilyRegistry()
        registry.bind({"servers": {"fliggy": {
            "enabled": True, "role": "travel_booking", "transport": "stdio",
            "command_env": "FLIGGY_MCP_COMMAND", "args_env": "FLIGGY_MCP_ARGS",
            "timeout_s": 30, "circuit": {"failure_threshold": 3, "cooldown_s": 60},
        }}})
        monkeypatch.setenv("FLIGGY_MCP_COMMAND", "fake-flyai-cli")
        monkeypatch.setenv("FLIGGY_MCP_ARGS", "--stdio")
        calls: list[Any] = []
        self._install_fake_client(monkeypatch, calls)

        from app.agent.tools.travel import guards

        tool_a = await registry.acquire_travel_tool("fliggy")  # 先无 interceptor
        assert calls == [[]]
        assert not registry._travel_interceptors.get("fliggy")  # noqa: SLF001

        interceptor_b = guards.ToolCallLimitInterceptor(guards.ToolCallBudget({"fliggy_search": 3}))
        tool_b = await registry.acquire_travel_tool("fliggy", tool_interceptors=[interceptor_b])
        assert tool_b is tool_a  # 缓存命中
        assert len(calls) == 1  # 零重装载（未装实例无法补挂，wrapper 计账兜底）
        assert not registry._travel_interceptors.get("fliggy")  # noqa: SLF001
        assert interceptor_b.budget.count_of("fliggy_search") == 0  # 未被虚计

    def test_rebind_duck_typed_without_travel_import(self) -> None:
        """rebind 走 duck-typed 方法探测——registry 零 import travel.guards 面
        （具象 interceptor 类不进 registry；分层铁律——amap 装载本体惰性 import
        先例为独立注释钉定面，不在本锚范围）。"""
        from pathlib import Path

        import app.agent.tools.registry as registry_module

        text = Path(registry_module.__file__).read_text(encoding="utf-8")
        assert "from app.agent.tools.travel.guards" not in text  # guards 面零引用
        assert "rebind_from" in text  # duck-typed 方法探测在位

    async def test_aclose_clears_travel_interceptors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        registry = _FamilyRegistry()
        monkeypatch.setenv("FLIGGY_MCP_COMMAND", "fake-flyai-cli")
        monkeypatch.setenv("FLIGGY_MCP_ARGS", "--stdio")
        calls: list[Any] = []
        self._install_fake_client(monkeypatch, calls)
        registry._travel_interceptors["fliggy"] = ["stale"]  # noqa: SLF001
        await registry.aclose()
        assert registry._travel_interceptors == {}  # 生命周期收口同族


class TestFamilySurfaceIsolation:
    def test_family_sources_whitelist_is_amap_only(self) -> None:
        """源族白名单仅 amap（travel 通道不混入 fast 搜索面/读取链——G3 物理隔离）。"""
        assert TOOL_FAMILY_SOURCES == frozenset({"amap"})
        assert "amap" not in SEARCH_SOURCE_NAMES
        assert "amap" not in READ_SOURCE_NAMES
        assert AMAP_SOURCE == "amap"

    def test_existing_single_tool_path_untouched(self) -> None:
        """G3 锚：单工具源族映射与源白名单逐字节不动（存量 registry 测试零改动通过）。

        批次 3 护栏集成轨增注：_EXPECTED_TOOL_NAMES 合法增列 travel 单工具源行
        （fliggy_search——acquire_travel_tool 扩展位，fliggy 轨回执钉死的「批次 3
        middleware/registry 扩展位段」）；SEARCH/READ 双链映射面仍逐字节不动——
        本锚对两者的逐字断言（tavily/searxng/firecrawl 三键）原样保留。
        """
        from app.agent.tools.registry import (
            _EXPECTED_TOOL_NAMES,
            READ_TOOL_NAMES,
            SEARCH_TOOL_NAMES,
            TRAVEL_TOOL_NAMES,
        )

        assert SEARCH_TOOL_NAMES["tavily"] == "tavily_search"
        assert SEARCH_TOOL_NAMES["searxng"] == "searxng_search"
        assert READ_TOOL_NAMES["firecrawl"] == "firecrawl_scrape"
        assert _EXPECTED_TOOL_NAMES == {
            **SEARCH_TOOL_NAMES,
            **READ_TOOL_NAMES,
            **TRAVEL_TOOL_NAMES,
        }
        assert TRAVEL_TOOL_NAMES == {"fliggy": "fliggy_search"}
        assert "amap" not in _EXPECTED_TOOL_NAMES  # 族源不经单工具映射表


def test_no_vacuous_test_functions_in_this_module() -> None:
    """AST 哨兵（test_tools_registry.py 同款纪律——防空壳假绿）。"""
    import ast
    from pathlib import Path

    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    vacuous: list[str] = []
    for node in tree.body:
        if not (isinstance(node, ast.FunctionDef) and node.name.startswith("test_")):
            continue
        body = list(node.body)
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            body = body[1:]
        meaningful = [
            s
            for s in body
            if not isinstance(
                s,
                (
                    ast.Import,
                    ast.ImportFrom,
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                    ast.Pass,
                    ast.Return,
                ),
            )
        ]
        if not meaningful:
            vacuous.append(node.name)
    assert vacuous == [], f"空壳测试函数（无可执行语句）: {vacuous}"
