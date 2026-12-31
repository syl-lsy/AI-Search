"""integration：travel 三通道真链形态测试（requires_search——凭证缺失一律 skip 不硬凑）。

口径（DEV §4 integration / 单测纪律交接）：真实 MCP/REST 连接 + 真实调用，**断言
结构不断言内容**（信封键集与类型、data_tier 值域、降级链臂位）。凭证缺失逐通道
skip（.env 凭证组；探针报告 2026-12-26 key 已填的部署形态下为活跃用例）。

钉住的形态（unit 层假体不可替代的真链证据）：
- fliggy：registry.acquire_travel_tool 真装载（stdio spawn wrapper→flyai-cli）+
  interceptor 预算挂载形态（真 MCP 工具面 36 参数 schema 保真）；
- amap：registry.acquire_tool_family 真装载 → AmapChannel → issued wrapper
  （amap_poi 二跳 GCJ-02 形态）；
- qweather→amap：travel_weather 两跳链真链（和风 geo+daily / 高德兜底臂）；
- 发放工厂端到端：build_travel_tools("attraction") 真装载形态（白名单 5 件 +
  budget/breakers 组装）。
"""

import copy
import json
from typing import Any

import pytest

from app.config_center.defaults import MCP_CONFIG, SPEC_CONFIG
from app.agent.tools.registry import ToolRegistry

pytestmark = pytest.mark.requires_search


def _travel_snapshot() -> dict[str, Any]:
    """测试本地快照：travel 三通道翻 enabled=true（G3 缺省 false——快照拷贝不碰
    种子；翻键=本测试前提而非全局行为变更）。"""
    snapshot = copy.deepcopy(MCP_CONFIG)
    for name in ("fliggy", "amap", "qweather"):
        if name in snapshot.get("servers", {}):
            snapshot["servers"][name]["enabled"] = True
    return snapshot


def _travel_spec() -> dict[str, Any]:
    """测试本地 spec 快照：weather 门翻 enabled=true（双评 P2 修复——与
    _travel_snapshot 翻 mcp enabled 同款，本地拷贝不碰种子；SPEC_CONFIG 种子
    travel.weather.enabled=false 下真凭证形态 weather 工具走 disabled 信封零外呼，
    「真链」用例断言恒过=假绿）。"""
    spec = copy.deepcopy(SPEC_CONFIG)
    travel = spec.setdefault("travel", {})
    weather = travel.setdefault("weather", {})
    weather["enabled"] = True
    return spec


def _channel_ready(name: str) -> str | None:
    """单通道凭证探活；缺失原因（None=就绪）。值绝不打印。"""
    from app.core.config import mcp_settings

    entry = MCP_CONFIG["servers"].get(name) or {}
    auth = entry.get("auth")
    if auth:
        secret = getattr(mcp_settings, str(auth).lower(), None)
        if secret is None or not secret.get_secret_value().strip():
            return f"缺凭证：{auth} 为空"
    for pointer in (entry.get("command_env"), entry.get("url_env")):
        if pointer and not ToolRegistry._resolve_pointer(str(pointer)).strip():  # noqa: SLF001 —— 探针复用解析器
            return f"缺连接指针：{pointer} 为空"
    return None


def _fliggy_wrapper_ready() -> str | None:
    """fliggy 需 wrapper 指针 + flyai-cli 启动指针（wrapper 侧 env 契约）。"""
    reason = _channel_ready("fliggy")
    if reason:
        return reason
    from app.agent.tools.registry import ToolRegistry

    for pointer in ("FLYAI_CLI_COMMAND", "FLYAI_CLI_ARGS"):
        if not ToolRegistry._resolve_pointer(pointer).strip():  # noqa: SLF001
            return f"缺 flyai-cli 启动指针：{pointer} 为空（wrapper 无法 spawn CLI）"
    return None


def _unwrap_external_if_wrapped(raw: str) -> str:
    """通道出参包裹体解包（成功臂经 <external_content> 包裹——lens③ 铁律；
    固定文本系统注臂〔disabled/param〕不包裹原样返回）。"""
    if raw.startswith("<external_content ") and raw.endswith("</external_content>"):
        return raw.split("\n", 1)[1].rsplit("\n</external_content>", 1)[0]
    return raw


class TestAmapRealChain:
    async def test_family_load_and_poi_wrapper(self) -> None:
        reason = _channel_ready("amap")
        if reason:
            pytest.skip(f"amap 凭证缺失 skip：{reason}")
        from app.agent.tools.travel import toolkit

        registry = ToolRegistry()
        registry.bind(_travel_snapshot())
        channel = await toolkit._default_amap_channel(  # noqa: SLF001 —— integration 走生产缺省装载路径
            _travel_snapshot(), registry, registry.breakers.setdefault("amap"), lambda: 0.0
        )
        assert channel is not None
        tools = {t.name: t for t in toolkit.build_amap_tools(channel)}
        assert {"amap_poi", "amap_route", "amap_weather"} <= set(tools)
        payload = json.loads(
            _unwrap_external_if_wrapped(
                await tools["amap_poi"].ainvoke({"query": "西湖", "city": "杭州", "detail_limit": 1})
            )
        )
        assert isinstance(payload, dict) and isinstance(payload.get("pois"), list)
        if payload["pois"]:
            first = payload["pois"][0]
            assert isinstance(first, dict)  # 结构断言：条目为对象（坐标/名称不断言内容）

    async def test_weather_toolchain_real(self) -> None:
        reason = _channel_ready("qweather")
        if reason:
            pytest.skip(f"qweather 凭证缺失 skip：{reason}")
        from app.agent.tools.travel import toolkit
        from app.agent.tools.travel.qweather import QWeatherClient

        registry = ToolRegistry()
        snapshot = _travel_snapshot()
        spec = _travel_spec()  # weather 门本地翻 true（假绿修复——第一跳真实外呼）
        registry.bind(snapshot)
        qw = toolkit._default_qweather_client(snapshot, spec)  # noqa: SLF001
        assert qw is not None and isinstance(qw, QWeatherClient)
        channel = await toolkit._default_amap_channel(  # noqa: SLF001
            snapshot, registry, registry.breakers.setdefault("amap"), lambda: 0.0
        )
        set_ = await toolkit.build_travel_tools(
            "attraction",
            spec=spec,
            registry=registry,
            search_chain=None,
            mcp_snapshot=snapshot,
            qweather_client=qw,
            amap_channel=channel,
        )
        weather = next(t for t in set_.tools if t.name == "travel_weather")
        payload = json.loads(_unwrap_external_if_wrapped(await weather.ainvoke({"city": "杭州"})))
        # 结构断言（不断言天气内容）：ok 布尔 + source 链序 + data_tier 值域；
        # **disabled 信封=假绿形态排除**（spec 门本地已翻 true——disabled 出现即
        # 门未生效，零真链外呼的恒过形态）
        assert isinstance(payload.get("ok"), bool)
        assert payload.get("source") in ("qweather", "amap", "chain:qweather->amap")
        assert payload.get("data_tier") in ("verified", "unverified")
        assert (payload.get("error") or {}).get("category") != "disabled"
        if payload["ok"] is False:
            # 双跳失败=真实供给形态：unverified 信封键集（不硬凑 skip）
            assert payload["error"]


class TestFliggyRealChain:
    async def test_wrapper_load_via_registry(self) -> None:
        reason = _fliggy_wrapper_ready()
        if reason:
            pytest.skip(f"fliggy 指针缺失 skip：{reason}")
        from app.agent.tools.travel import toolkit
        from app.agent.tools.travel.guards import ToolCallBudget

        registry = ToolRegistry()
        snapshot = _travel_snapshot()
        registry.bind(snapshot)
        budget = ToolCallBudget({"fliggy_search": 10})
        inner = await toolkit._default_fliggy_loader(snapshot, registry, budget)  # noqa: SLF001
        assert inner is not None
        assert getattr(inner, "name") == "fliggy_search"

    async def test_issued_wrapper_real_call(self) -> None:
        reason = _fliggy_wrapper_ready()
        if reason:
            pytest.skip(f"fliggy 指针缺失 skip：{reason}")
        from app.agent.tools.travel import toolkit

        registry = ToolRegistry()
        snapshot = _travel_snapshot()
        registry.bind(snapshot)
        set_ = await toolkit.build_travel_tools(
            "transport",
            spec=SPEC_CONFIG,
            registry=registry,
            search_chain=None,  # 降级臂断链形态（主臂成功则不触达）
            mcp_snapshot=snapshot,
        )
        fliggy = next(t for t in set_.tools if t.name == "fliggy_search")
        text = await fliggy.ainvoke(
            {"command": "search-flight", "origin": "上海", "destination": "成都", "dep_date": "2027-03-10"}
        )
        # 结构断言：主臂返回 <external_content> 包裹业务信封（lens③ 铁律）或降级臂
        # 标注文本——两类形态均合法
        assert isinstance(text, str) and text
        is_wrapped = text.lstrip().startswith("<external_content") and text.rstrip().endswith(
            "</external_content>"
        )
        is_degraded = "降级" in text or "不可用" in text
        assert is_wrapped or is_degraded  # 零裸异常穿出（失败形态入降级链——立项 §3.5）
        if is_wrapped:
            envelope = json.loads(_unwrap_external_if_wrapped(text))
            assert isinstance(envelope, dict)  # 包裹体内=业务 JSON 信封（键集不断言内容）


class TestFactoryRealAssembly:
    async def test_attraction_set_real_loaders(self) -> None:
        skips = [r for r in (_channel_ready("amap"), _channel_ready("qweather")) if r]
        if len(skips) == 2:
            pytest.skip(f"travel 通道凭证缺失 skip：{skips}")
        from app.agent.tools.travel import toolkit

        registry = ToolRegistry()
        snapshot = _travel_snapshot()
        registry.bind(snapshot)
        set_ = await toolkit.build_travel_tools(
            "attraction",
            spec=SPEC_CONFIG,
            registry=registry,
            search_chain=None,  # 搜索链凭证面归 test_search_sources——本用例只证发放形态
            mcp_snapshot=snapshot,
        )
        names = {t.name for t in set_.tools}
        assert names == {"fliggy_search", "amap_poi", "web_search", "url_reader", "travel_weather"}
        assert set_.budget.limit_of("amap_route") == 30  # 种子提案值消费
        assert {"fliggy", "amap", "qweather"} <= set(set_.breakers)
