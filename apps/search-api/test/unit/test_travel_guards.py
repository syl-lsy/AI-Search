"""unit 层：travel 工具面护栏五件（批次 3 护栏集成轨——guards.py）。

钉住的语义（契约溯源，逐条对应测试）：
- **白名单**（立项 §3.2 表为准）：travel 四专家各自独立工具表——
  交通=fliggy_search+web_search+url_reader+amap_route；酒店=fliggy_search+
  web_search+url_reader；景点=fliggy_search+amap_poi+web_search+url_reader+
  travel_weather；美食=amap_poi+web_search+url_reader。越权调用直接拒绝
  （TravelToolRejectionError，不桩化——deep R36 桩形态在 travel 白名单面不适用）；
- **超时**：单调用 asyncio.timeout 包络（registry.py:549 guarded_source_call 先例）
  ——超时转 TravelToolTimeoutError（retryable 连接/超时类），消息限长脱敏；
- **退避**：指数退避（registry.py:124/:702 先例）消费 spec.travel.retry 键族
  （{max_attempts:3, initial_interval_s:1, backoff_factor:2.0, jitter:true} 种子）
  ——只重试 retryable（连接类/超时类，`is_connection_failure` + 通道件 retryable
  旗标），确定性失败零重试；
- **熔断**：复用 registry.CircuitBreaker（registry.py:163），参数消费 mcp.json
  per-source `circuit` 键（failure_threshold/cooldown_s——registry.bind 同款解析）；
- **调用上限**：每工具每专家轮内计数（spec.travel.tool_limits 消费：
  fliggy_search≤10/amap_route≤30）——机制按锁定依赖实证裁定=langchain-mcp-adapters
  0.3.2 `ToolCallInterceptor`（本测试文件以假体 session 实证短路：超限 ToolMessage
  返回零物理外呼、`runtime.tool_call_id` 正确回填；registry.py guard.py 先例形态），
  超限拒绝返回固定引导注（零插值零 payload 回显——deep `_SEARCH_BUDGET_EXHAUSTED_NOTE`
  桩注纪律）。

全 mock 零网络零真 MCP 客户端（unit 层纪律）；真链 integration 归
test/integration/test_travel_toolkit_integration.py（凭证缺失一律 skip）。
"""

import asyncio
import json
import time
from typing import Any

import pytest
from mcp.types import CallToolResult, TextContent, Tool as MCPTool
from langchain_core.messages import ToolMessage

from app.agent.guards import RetryPolicy
from app.agent.tools.registry import CircuitBreaker
from app.agent.tools.travel import guards


# ── 白名单（五件之一）──


class TestRoleWhitelist:
    """立项 §3.2 四专家工具表 + 越权拒绝。"""

    def test_transport_table_matches_initiation_3_2(self) -> None:
        # 交通=fliggy+web_search+url_reader+amap 路径
        assert guards.resolve_role_tools("transport") == frozenset(
            {"fliggy_search", "web_search", "url_reader", "amap_route"}
        )

    def test_hotel_table_matches_initiation_3_2(self) -> None:
        # 酒店=fliggy+web_search+url_reader（无 amap）
        assert guards.resolve_role_tools("hotel") == frozenset(
            {"fliggy_search", "web_search", "url_reader"}
        )

    def test_attraction_table_matches_initiation_3_2(self) -> None:
        # 景点=fliggy+amap_poi+web_search+url_reader（+travel_weather=OQ-13 天气链）
        assert guards.resolve_role_tools("attraction") == frozenset(
            {
                "fliggy_search",
                "amap_poi",
                "web_search",
                "url_reader",
                "travel_weather",
            }
        )

    def test_dining_table_matches_initiation_3_2(self) -> None:
        # 美食=amap_poi+web_search+url_reader（无 fliggy——OQ-1 小红书走搜索通道）
        assert guards.resolve_role_tools("dining") == frozenset(
            {"amap_poi", "web_search", "url_reader"}
        )

    @pytest.mark.parametrize("role", guards.TRAVEL_ROLES)
    def test_all_roles_resolvable(self, role: str) -> None:
        assert guards.resolve_role_tools(role)  # 非空工具表

    def test_unknown_role_rejected(self) -> None:
        with pytest.raises(ValueError, match="专家角色"):
            guards.resolve_role_tools("planner")

    @pytest.mark.parametrize(
        ("role", "tool"),
        [
            ("hotel", "amap_poi"),  # 越权：酒店无 amap
            ("hotel", "amap_route"),
            ("dining", "fliggy_search"),  # 越权：美食无 fliggy
            ("transport", "amap_poi"),  # 交通=仅 amap 路径（立项 §3.2）
            ("dining", "travel_weather"),
        ],
    )
    def test_out_of_scope_call_rejected_not_stubbed(self, role: str, tool: str) -> None:
        # 越权调用直接拒绝（不桩化——与 deep R36 桩形态的分界）
        with pytest.raises(guards.TravelToolRejectionError):
            guards.ensure_role_tool(role, tool)

    def test_in_scope_call_passes(self) -> None:
        guards.ensure_role_tool("transport", "fliggy_search")  # 不抛即过
        guards.ensure_role_tool("dining", "amap_poi")

    def test_role_rejection_note_is_fixed_template_with_named_interpolation(self) -> None:
        """残余 #4 裁定：实现为「固定模板 + 具名插值（tool/role 为代码侧枚举/工具名，
        非外部内容载荷）」，与 .format 实装一致——注释已按实装钉正。"""
        with pytest.raises(guards.TravelToolRejectionError) as excinfo:
            guards.ensure_role_tool("hotel", "amap_poi")
        note = str(excinfo.value)
        assert note == guards._ROLE_REJECTION_NOTE.format(tool="amap_poi", role="hotel")
        assert "amap_poi" in note and "hotel" in note
        assert "{tool}" not in note and "{role}" not in note


# ── 超时（五件之二）──


class TestCallTimeout:
    async def test_fast_call_passes_through(self) -> None:
        async def fast() -> str:
            await asyncio.sleep(0)
            return "ok"

        assert await guards.call_with_timeout(fast, timeout_s=1.0, label="probe") == "ok"

    async def test_slow_call_raises_travel_timeout_error(self) -> None:
        async def slow() -> None:
            await asyncio.sleep(0.5)

        with pytest.raises(guards.TravelToolTimeoutError):
            await guards.call_with_timeout(slow, timeout_s=0.01, label="fliggy_search")

    async def test_timeout_error_is_retryable_with_limit_in_message(self) -> None:
        async def slow() -> None:
            await asyncio.sleep(0.5)

        with pytest.raises(guards.TravelToolTimeoutError) as excinfo:
            await guards.call_with_timeout(slow, timeout_s=0.01, label="fliggy_search")
        assert excinfo.value.retryable is True  # 超时类=可重试（registry SourceCallError 同族）
        assert "fliggy_search" in str(excinfo.value)
        assert "0.01" in str(excinfo.value)

    async def test_timeout_error_message_length_capped(self) -> None:
        async def boom() -> None:
            raise ValueError("x" * 5000)  # 超长外部派生文本（sanitize_log_text 限长）

        with pytest.raises(guards.TravelGuardError) as excinfo:
            await guards.call_with_timeout(boom, timeout_s=5.0, label="probe")
        assert len(str(excinfo.value)) <= 500  # 限长出口（sanitize_log_text 同族纪律）

    async def test_non_timeout_exception_propagates_as_guard_error(self) -> None:
        async def boom() -> None:
            raise RuntimeError("upstream blew up")

        with pytest.raises(guards.TravelGuardError):
            await guards.call_with_timeout(boom, timeout_s=1.0, label="probe")

    async def test_generic_exception_masks_secret_query_blind_spot(self) -> None:
        """通用分支异常消息掩码 `key=` URL query 盲区（评审 P2 脱敏同族——amap 装载
        URL=`…?key=AMAP_WEB_KEY` 形态被 httpx/adapters 深层异常携带时，键值不在手
        也按参数名形态掩值；先 redact 后 sanitize 限长的组合次序铁律）。"""
        async def boom() -> None:
            raise RuntimeError(
                "connect failed: https://mcp.amap.com/mcp?key=amap-web-secret-value&q=city"
            )

        with pytest.raises(guards.TravelGuardError) as excinfo:
            await guards.call_with_timeout(boom, timeout_s=1.0, label="amap")
        message = str(excinfo.value)
        assert "amap-web-secret-value" not in message  # 密钥值零直透
        assert "key=***" in message  # 盲区掩码在位
        assert "q=city" in message  # 非密钥参数逐字保留

    async def test_generic_exception_cause_chain_masks_secret_query(self) -> None:
        """异常链深脱敏（双评 P2 安全 lens①）：`raise … from 原始异常` 会把键值经
        traceback 链写进带栈日志（logger.exception 标准形态）——__cause__ 替换为
        「类型名 + 脱敏消息」替代件（traceback.format_exception 全链断言）。"""
        import traceback

        async def boom() -> None:
            raise RuntimeError(
                "connect failed: https://mcp.amap.com/mcp?key=amap-web-secret-value&q=city"
            )

        with pytest.raises(guards.TravelGuardError) as excinfo:
            await guards.call_with_timeout(boom, timeout_s=1.0, label="amap")
        exc = excinfo.value
        formatted = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        assert "amap-web-secret-value" not in formatted  # 红：__cause__ 链带原始异常
        assert "key=***" in formatted  # 盲区掩码在位
        assert "RuntimeError" in formatted  # 类型名保留（诊断语义）


# ── 退避（五件之三）──


class TestBackoff:
    @staticmethod
    def _sleep_recorder(sleeps: list[float]) -> Any:
        """异步 sleep 假体：记录退避序列值（生产恒 asyncio.sleep）。"""

        async def _sleep(delay: float) -> None:
            sleeps.append(delay)

        return _sleep

    def test_policy_from_spec_seed_values(self) -> None:
        # defaults.py spec.travel.retry 种子：3/1/2.0/jitter
        spec = {"travel": {"retry": {"max_attempts": 3, "initial_interval_s": 1, "backoff_factor": 2.0, "jitter": True}}}
        policy = guards.travel_retry_policy(spec)
        assert (policy.max_attempts, policy.initial_interval_s, policy.backoff_factor, policy.jitter) == (3, 1, 2.0, True)

    def test_policy_missing_section_falls_back_to_default(self) -> None:
        policy = guards.travel_retry_policy({})
        assert policy == RetryPolicy()  # 缺省=app/agent/guards RetryPolicy 内置默认

    def test_policy_garbage_values_fall_back(self) -> None:
        policy = guards.travel_retry_policy({"travel": {"retry": {"max_attempts": 0, "backoff_factor": 0}}})
        assert policy.max_attempts >= 1
        assert policy.backoff_factor >= 1

    def test_delay_exponential_no_jitter(self) -> None:
        policy = RetryPolicy(initial_interval_s=1, backoff_factor=2.0, jitter=False)
        assert [guards.backoff_delay_s(policy, i) for i in range(3)] == [1.0, 2.0, 4.0]

    def test_delay_jitter_bounded(self) -> None:
        policy = RetryPolicy(initial_interval_s=1, backoff_factor=2.0, jitter=True)
        for i in range(3):
            assert 0 <= guards.backoff_delay_s(policy, i) <= 1 * (2.0**i)

    async def test_retry_retries_retryable_then_succeeds(self) -> None:
        sleeps: list[float] = []
        calls = 0

        async def flaky() -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TimeoutError("transient timeout")  # 连接/超时类→可重试
            return "ok"

        policy = RetryPolicy(max_attempts=3, initial_interval_s=1, backoff_factor=2.0, jitter=False)
        result = await guards.retry_with_backoff(
            flaky, policy, sleep=self._sleep_recorder(sleeps), clock=time.monotonic
        )
        assert result == "ok"
        assert calls == 2
        assert sleeps == [1.0]  # 指数序列首次退避 1s

    async def test_retry_non_retryable_raises_immediately(self) -> None:
        sleeps: list[float] = []
        calls = 0

        async def broken() -> None:
            nonlocal calls
            calls += 1
            raise ValueError("deterministic failure")  # 编程错误族不重试

        policy = RetryPolicy(max_attempts=3, initial_interval_s=1, backoff_factor=2.0, jitter=False)
        with pytest.raises(ValueError):
            await guards.retry_with_backoff(broken, policy, sleep=self._sleep_recorder(sleeps), clock=time.monotonic)
        assert calls == 1  # 零重试
        assert sleeps == []

    async def test_retry_exhaustion_raises_last(self) -> None:
        sleeps: list[float] = []
        calls = 0

        async def always_timeout() -> None:
            nonlocal calls
            calls += 1
            raise TimeoutError(f"timeout #{calls}")

        policy = RetryPolicy(max_attempts=3, initial_interval_s=1, backoff_factor=2.0, jitter=False)
        with pytest.raises(TimeoutError):
            await guards.retry_with_backoff(always_timeout, policy, sleep=self._sleep_recorder(sleeps), clock=time.monotonic)
        assert calls == 3  # 首试+2 重试（max_attempts 封顶）
        assert sleeps == [1.0, 2.0]  # 指数退避序列

    async def test_channel_retryable_flag_honored(self) -> None:
        """通道件 retryable 旗标（AmapToolError.retryable）优先于类型判定。"""

        class ChannelError(Exception):
            retryable = False  # 通道已裁定不重试（如上游入参拒绝）

        calls = 0

        async def fail() -> None:
            nonlocal calls
            calls += 1
            raise ChannelError("silent failure shape")

        policy = RetryPolicy(max_attempts=3)
        with pytest.raises(ChannelError):
            await guards.retry_with_backoff(fail, policy, sleep=self._sleep_recorder([]), clock=time.monotonic)
        assert calls == 1

    async def test_deadline_aware_gives_up_retry(self) -> None:
        """deadline-aware（guards.TurnDeadline 先例）：剩余预算不足即放弃重试。"""

        class _Deadline:
            def can_attempt(self, _cost: float) -> bool:
                return False  # 预算耗尽

        sleeps: list[float] = []

        async def fail() -> None:
            raise TimeoutError("timeout")

        policy = RetryPolicy(max_attempts=3, initial_interval_s=1, backoff_factor=2.0, jitter=False)
        with pytest.raises(TimeoutError):
            await guards.retry_with_backoff(
                fail, policy, sleep=self._sleep_recorder(sleeps), clock=time.monotonic, deadline=_Deadline()
            )
        assert sleeps == []  # 首试后预算门拦截——零退避 sleep


# ── 熔断（五件之四）──


class TestCircuitBreaker:
    def test_breaker_from_entry_circuit_keys(self) -> None:
        # mcp.json fliggy 条目 circuit 键（契约 §2：failure_threshold=3/cooldown_s=60）
        entry = {"circuit": {"failure_threshold": 3, "cooldown_s": 60}}
        breaker = guards.breaker_from_entry(entry)
        assert isinstance(breaker, CircuitBreaker)
        assert breaker.failure_threshold == 3
        assert breaker.cooldown_s == 60.0

    def test_breaker_from_entry_missing_or_garbage_falls_back(self) -> None:
        breaker = guards.breaker_from_entry({})
        assert breaker.failure_threshold == 3  # registry.bind 同款缺省
        assert breaker.cooldown_s == 60.0
        garbage = guards.breaker_from_entry({"circuit": {"failure_threshold": "abc", "cooldown_s": None}})
        assert garbage.failure_threshold == 3
        assert garbage.cooldown_s == 60.0

    def test_breaker_opens_after_threshold_then_half_open(self) -> None:
        breaker = CircuitBreaker(failure_threshold=3, cooldown_s=60.0)
        now = 1000.0
        for _ in range(3):
            breaker.record_failure(now)
        assert breaker.is_open(now)  # 达阈值开路
        assert not breaker.is_open(now + 61.0)  # 冷却期满=半开放行


# ── 调用上限（五件之五）──


class TestToolCallBudget:
    def test_limits_from_spec_travel_tool_limits(self) -> None:
        budget = guards.ToolCallBudget({"fliggy_search": 10, "amap_route": 30})
        assert budget.limit_of("fliggy_search") == 10
        assert budget.limit_of("amap_route") == 30
        assert budget.limit_of("web_search") is None  # 无上限键=不限（其余工具随批次 3+ 扩键）

    def test_check_passes_until_limit_then_rejects(self) -> None:
        budget = guards.ToolCallBudget({"fliggy_search": 2})
        budget.check("fliggy_search")  # 0 < 2 放行
        budget.record("fliggy_search")
        budget.check("fliggy_search")  # 1 < 2 放行（limit=2 ⇒ 第 2 次可调）
        budget.record("fliggy_search")
        with pytest.raises(guards.TravelBudgetExhaustedError):
            budget.check("fliggy_search")  # 2 ≥ 2：第 3 次超限拒绝

    def test_rejection_note_is_fixed_structured_text(self) -> None:
        budget = guards.ToolCallBudget({"fliggy_search": 1})
        budget.record("fliggy_search")
        with pytest.raises(guards.TravelBudgetExhaustedError) as excinfo:
            budget.check("fliggy_search", args={"origin": "上海", "dep_date": "2027-01-01"})
        note = str(excinfo.value)
        assert "上限" in note
        assert "已有" in note  # 引导用已有结果收尾
        # 固定注零插值零 payload 回显（R36 桩注纪律——入参值零泄漏）
        assert "上海" not in note
        assert "2027-01-01" not in note
        assert guards.BUDGET_EXHAUSTED_NOTE == note  # 恒等固定文本

    def test_unlisted_tool_unlimited(self) -> None:
        budget = guards.ToolCallBudget({"fliggy_search": 1})
        for _ in range(5):
            budget.check("web_search")
            budget.record("web_search")  # 无上限键=永不拒绝

    def test_extended_tool_limit_keys_consumed(self) -> None:
        """资源耗尽面（本工单）：四个新增 tool_limits 键被同一 budget 通用消费——
        amap_poi/web_search/url_reader/travel_weather 均按上限拒第 N+1 次。"""
        limits = {
            "fliggy_search": 10, "amap_route": 30,
            "amap_poi": 10, "web_search": 10, "url_reader": 15, "travel_weather": 5,
        }
        for tool_name, limit in limits.items():
            budget = guards.ToolCallBudget({tool_name: limit})
            assert budget.limit_of(tool_name) == limit
            for _ in range(limit):
                budget.check(tool_name)
                budget.record(tool_name)
            with pytest.raises(guards.TravelBudgetExhaustedError):
                budget.check(tool_name)


class TestToolCallLimitInterceptor:
    """机制实证：langchain-mcp-adapters 0.3.2 ToolCallInterceptor 短路形态
    （本批锁定依赖源码+假体 session 探针裁定——fallback_chain 见回执 decisions）。"""

    @staticmethod
    def _fake_mcp_tool(session: Any, limit: int) -> Any:
        from langchain_mcp_adapters.tools import convert_mcp_tool_to_langchain_tool

        class FakeSession:
            def __init__(self) -> None:
                self.calls = 0

            async def call_tool(self, name: str, args: dict, progress_callback: Any = None) -> CallToolResult:
                self.calls += 1
                return CallToolResult(
                    content=[TextContent(type="text", text=f"REAL:{self.calls}")], isError=False
                )

        tool_mcp = MCPTool(name="fliggy_search", inputSchema={"type": "object", "properties": {}, "required": []})
        return convert_mcp_tool_to_langchain_tool(
            session,
            tool_mcp,
            tool_interceptors=[guards.ToolCallLimitInterceptor(guards.ToolCallBudget({"fliggy_search": limit}))],
            server_name="fliggy",
        )

    async def test_interceptor_counts_and_short_circuits(self) -> None:
        session = type("S", (), {"calls": 0})()
        session.calls = 0

        async def call_tool(name: str, args: dict, progress_callback: Any = None) -> CallToolResult:
            session.calls += 1
            return CallToolResult(content=[TextContent(type="text", text=f"REAL:{session.calls}")], isError=False)

        session.call_tool = call_tool  # type: ignore[method-assign]
        tool = self._fake_mcp_tool(session, limit=2)
        for _ in range(2):
            result = await tool.ainvoke({"origin": "上海"})
            assert "REAL:" in json.dumps(result, ensure_ascii=False)
        # 第 3 次起短路：ToolMessage 固定注、零物理外呼
        for _ in range(2):
            result = await tool.ainvoke({"origin": "上海"})
            assert isinstance(result, ToolMessage)
            assert "上限" in str(result.content)
            assert "已有" in str(result.content)
            assert "上海" not in str(result.content)  # 零 payload 回显
        assert session.calls == 2  # 超限拒绝零物理外呼

    async def test_interceptor_out_of_graph_tool_call_id_fallback(self) -> None:
        """图外直调（runtime=None）：tool_call_id 回落 request.name——恒非空。"""
        session = type("S", (), {"calls": 0})()

        async def call_tool(name: str, args: dict, progress_callback: Any = None) -> CallToolResult:
            session.calls += 1
            return CallToolResult(content=[TextContent(type="text", text="REAL")], isError=False)

        session.call_tool = call_tool  # type: ignore[method-assign]
        tool = self._fake_mcp_tool(session, limit=1)
        await tool.ainvoke({"origin": "x"})  # 第 1 次放行
        rejected = await tool.ainvoke({"origin": "x"})
        assert isinstance(rejected, ToolMessage)
        assert rejected.tool_call_id  # 恒非空（图内=runtime.tool_call_id，图外=request.name）

    async def test_interceptor_in_graph_rejection_form(self) -> None:
        """图内形态（langgraph ToolRuntime 注入）：tool_call_id=真实 call id——
        机制裁定证据（锁定依赖 langchain-mcp-adapters 0.3.2 短路形态在图内
        ToolNode 消费面的回执钉死）。"""
        from langgraph.prebuilt import ToolNode
        from langgraph.prebuilt.tool_node import ToolRuntime

        session = type("S", (), {"calls": 0})()

        async def call_tool(name: str, args: dict, progress_callback: Any = None) -> CallToolResult:
            session.calls += 1
            return CallToolResult(content=[TextContent(type="text", text="REAL")], isError=False)

        session.call_tool = call_tool  # type: ignore[method-assign]
        tool = self._fake_mcp_tool(session, limit=1)
        node = ToolNode([tool])
        runtime = ToolRuntime(
            state=[], tool_call_id="call_abc", config=None, context=None,
            store=None, stream_writer=None, tools=[tool],
        )
        call: dict[str, Any] = {
            "name": "fliggy_search", "args": {"origin": "x", "type": "tool_call"},
            "id": "call_abc", "type": "tool_call",
        }
        first = await node._arun_one(call, "dict", runtime)  # noqa: SLF001 —— 图内消费面实证
        second = await node._arun_one(call, "dict", runtime)  # noqa: SLF001
        assert session.calls == 1  # 第 2 次起短路零物理外呼
        assert isinstance(first, ToolMessage) and first.tool_call_id == "call_abc"
        assert isinstance(second, ToolMessage)
        assert second.tool_call_id == "call_abc"  # runtime.tool_call_id 正确回填
        assert "上限" in str(second.content) and "上海" not in str(second.content)
