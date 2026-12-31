"""travel 工具面护栏五件（批次 3 护栏集成轨——超时/退避/熔断/调用上限/白名单）。

契约溯源（冻结，不改语义）：
- 立项 `travel-initiation-20261129.md` §3.5 容错分层表「工具层」五行：
  超时=单调用 `asyncio.timeout` 包络（registry.py `guarded_source_call` 先例）；
  退避=指数退避（registry.py SOURCE_RETRY_DELAY_S/:702 先例）+ `spec.travel.retry`
  键族消费；熔断=连败计数→该源本轮 unhealthy 禁用（复用 registry.CircuitBreaker，
  参数按 mcp.json per-source `circuit` 键）；调用上限=每工具每专家轮内计数
  （`spec.travel.tool_limits` 消费：fliggy_search≤10/amap_route≤30，超限拒绝并
  引导用已有结果收尾）；白名单=按专家角色发放工具子集，越权调用**直接拒绝**
  （不桩化——travel 专家各自独立工具表，与 deep R36「桩非摘除」形态的分界：
  travel 面越权工具根本不发放，防御性二次拒绝仅作运行时兜底）；
- nacos-config.md §3 v1.77 `tool_limits`：{fliggy_search: 10, amap_route: 30}
  提案值；其余 travel 工具上限随批次 3+ 扩键——**无上限键=不限**；
- §2 v1.77 四通道条目 `circuit` 键：{failure_threshold: 3, cooldown_s: 60}
  （registry.bind 同款解析口径：max(1,int)/max(1.0,float)，非法回落缺省）；
- `retry` 键族：写法沿 §3 现行形态 `initial_interval_s × backoff_factor` + jitter
  （v1.3 写法）——解析复用 `app.agent.guards.retry_policy_from_spec(spec, "travel")`
  （图级 RetryPolicy 单一解析面，fast/deep 同族；非法值回落内置默认）。

**调用上限机制裁定（锁定依赖实证，2026-12-30 本轨）**：langchain-mcp-adapters
0.3.2 **已有 `tool_interceptors`**（`ToolCallInterceptor` Protocol +
`MultiServerMCPClient.__init__(tool_interceptors=...)` 实名参数，锁定版本源码
实证）→ 采用 ToolCallInterceptor 形态；langchain 1.4.9 `wrap_tool_call` /
内置 `ToolCallLimitMiddleware` 签名同窗核验在档、作为备胎**无需启用**。短路形态
实证（假体 session 探针，test_travel_guards.py）：interceptor 返回
`ToolMessage(content=引导注, tool_call_id=runtime.tool_call_id or request.name)`
即短路——零物理外呼、图内 tool_call_id 正确回填（langgraph ToolRuntime 注入面）。
wrapper 层工具（amap_poi/amap_route/web_search/url_reader/travel_weather——非
MCP 直载面）由 `ToolCallBudget` 在发放 wrapper 边界计数（同一 Budget 核；issued
面=唯一计账边界，防 1:N 物理外呼〔amap 二跳〕打穿 issued 语义）。

失败形态与降级链分工：护栏异常（本模块 TravelGuardError 族）由发放工厂
（toolkit.build_travel_tools）消费——熔断开路/超时/通道失败→降级臂
（fliggy→web_search、和风→高德，链序代码固定——OQ-13 不设 fallback_chain 热更键）；
调用上限拒绝=终态注（不降链——「引导用已有结果收尾」）。

**降级臂配额边界（残余 #6/本工单登记，不实现计账）**：fliggy 降级臂 web_search_fn
（toolkit `_make_fliggy_tool._fallback` → `_run_web_search`）不经 wrapper 的
budget.check/record——`web_search` 已在本工单登记 tool_limits 提案键，但该路径搜索
仍**不计入** web_search 配额（受 fliggy_search 自身配额约束上限）。按残余 #6 立项
口径只补记此边界、不实现计账；纳入计账挂后续扩键工单。

脱敏纪律（AGENTS 安全铁律 + ADR-005）：护栏异常消息一律经
`sanitize_log_text`（控制符剥除+限长）+ 键值零回显；超限引导注为固定文本
零插值零 payload 回显（deep `_SEARCH_BUDGET_EXHAUSTED_NOTE` 桩注纪律）。
"""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from app.agent.guards import RetryPolicy, is_connection_failure, retry_policy_from_spec
from app.agent.tools.registry import CircuitBreaker
from app.core.logger import redact_secret_query, sanitize_log_text, sanitized_cause

__all__ = [
    "BUDGET_EXHAUSTED_NOTE",
    "ROLE_TOOL_TABLES",
    "TRAVEL_ROLES",
    "ToolCallBudget",
    "ToolCallLimitInterceptor",
    "TravelBudgetExhaustedError",
    "TravelGuardError",
    "TravelSourceOpenError",
    "TravelToolRejectionError",
    "TravelToolTimeoutError",
    "backoff_delay_s",
    "breaker_from_entry",
    "call_with_timeout",
    "ensure_role_tool",
    "resolve_role_tools",
    "retry_with_backoff",
    "travel_retry_policy",
]

# ── 代码常量（与环境无关的纯逻辑值——配置三分法归代码层）──

#: 四专家域（api.md §7.2 subagents travel 域值封闭枚举——graphs/travel.py 同源）
TRAVEL_ROLES: tuple[str, ...] = ("transport", "hotel", "attraction", "dining")

#: 四专家独立工具表（立项 §3.2 白名单列为准；travel_weather=OQ-13 天气链发放面
#: ——attraction 域承载 days[].weather/weather-buffer archetype；issued 名=
#: spec.travel.tool_limits 键族同名面）
ROLE_TOOL_TABLES: dict[str, frozenset[str]] = {
    "transport": frozenset({"fliggy_search", "web_search", "url_reader", "amap_route"}),
    "hotel": frozenset({"fliggy_search", "web_search", "url_reader"}),
    "attraction": frozenset(
        {"fliggy_search", "amap_poi", "web_search", "url_reader", "travel_weather"}
    ),
    "dining": frozenset({"amap_poi", "web_search", "url_reader"}),
}

#: 越权拒绝注（固定模板 + 具名插值：tool/role 为代码侧枚举/工具名，非外部内容载荷、
#: 无调用参数回显——与 BUDGET_EXHAUSTED_NOTE 零插值分界：本注承载「哪个工具/哪个
#: 角色」的具名诊断，不插任何 LLM/上游派生文本；直接拒绝不桩化）
_ROLE_REJECTION_NOTE = (
    "（系统注：{tool} 不在 {role} 专家的工具白名单内（立项 §3.2 四专家工具表），"
    "本轮不可调用——请改用本专家工具或如实标注该信息未验证。）"
)

#: 调用上限超限引导注（固定文本——零插值零 payload 回显；R36 桩注纪律）。
#: 语义=「超限拒绝并引导用已有结果收尾」（立项 §3.5 工具层-调用上限行）
BUDGET_EXHAUSTED_NOTE = (
    "（系统注：本工具本轮调用上限已用尽（每工具每专家轮内配额），请停止重试、"
    "基于已有结果直接收尾；该域信息按已有数据如实标注即可。）"
)

#: 熔断器缺省参数（registry.bind 同款——mcp.json circuit 键缺失/非法回落面）
_DEFAULT_FAILURE_THRESHOLD = 3
_DEFAULT_COOLDOWN_S = 60.0

_TEXT_LIMIT = 200  # sanitize_log_text 缺省限长同口径


# ── 护栏异常族（消息一律已脱敏限长；retryable 镜像 registry.SourceCallError 分类）──


class TravelGuardError(Exception):
    """travel 工具面护栏异常基类（工厂降级臂消费面）。"""

    retryable: bool = False


class TravelToolTimeoutError(TravelGuardError):
    """单调用 asyncio.timeout 包络超时（连接/超时类=可重试）。"""

    retryable = True


class TravelSourceOpenError(TravelGuardError):
    """熔断开路——零外呼直接进降级臂（立项 §3.5「该源本轮 unhealthy 禁用」）。"""


class TravelBudgetExhaustedError(TravelGuardError):
    """调用上限超限——拒绝外呼；message=固定引导注（终态，不降链）。"""


class TravelToolRejectionError(TravelGuardError):
    """白名单越权调用——直接拒绝（不桩化）。"""


# ── 五件之一：白名单 ──


def resolve_role_tools(role: str) -> frozenset[str]:
    """专家角色 → 发放工具名子集（纯函数；未知角色一律拒绝）。"""
    table = ROLE_TOOL_TABLES.get(role)
    if table is None:
        raise ValueError(f"未知 travel 专家角色：{role}（合法面：{list(TRAVEL_ROLES)}）")
    return table


def ensure_role_tool(role: str, tool_name: str) -> None:
    """越权调用直接拒绝（运行时防御二次门——issued 面本就不含越权工具）。

    不桩化：与 deep R36 的分界——travel 面越权工具不保留在工具表（不发对象），
    本函数仅兜「工具对象逃逸出所属发放集」的调用（工厂发放 wrapper 入口消费）。
    """
    if tool_name not in resolve_role_tools(role):
        raise TravelToolRejectionError(
            _ROLE_REJECTION_NOTE.format(tool=tool_name, role=role)
        )


# ── 五件之二：超时（单调用 asyncio.timeout 包络）──


async def call_with_timeout(
    coro_factory: Callable[[], Awaitable[Any]],
    *,
    timeout_s: float,
    label: str,
) -> Any:
    """单调用包络（registry.py guarded_source_call 同款先例）。

    - 超时 → TravelToolTimeoutError（retryable=True——降级臂/退避面消费）；
    - 其余异常 → TravelGuardError（原异常链保留 `__cause__` 供诊断；消息经
      sanitize_log_text 限长——外部派生文本零直透）。
    `label` 仅为具名定位（通道件名），非用户输入。
    """
    try:
        async with asyncio.timeout(timeout_s):
            return await coro_factory()
    except TimeoutError as exc:
        raise TravelToolTimeoutError(
            f"{label} 调用超时（>{timeout_s:g}s 包络）——失败处置入降级链"
        ) from exc
    except asyncio.CancelledError:
        raise  # 取消非故障（R14② 口径）——原样上抛不吞
    except TravelGuardError:
        raise  # 护栏族异常原样上抛（超限拒绝等终态语义不被包络吞并转降级）
    except Exception as exc:
        # 脱敏同族（安全 lens①）：异常消息可能嵌完整装载 URL（`?key=…` query 盲区
        # ——header 脱敏拦不住）——先 redact_secret_query 掩盲区、后 sanitize_log_text
        # 限长（组合次序铁律：截断不得切进未掩码值，log_record.redact_secret_query 同款）。
        # __cause__ 链深脱敏（双评 P2）：原始异常对象零保留（traceback 级日志零泄漏）。
        raise TravelGuardError(
            f"{label} 调用失败："
            f"{sanitize_log_text(redact_secret_query(exc), limit=_TEXT_LIMIT)}"
        ) from sanitized_cause(exc)


# ── 五件之三：退避（指数退避 + spec.travel.retry 键族）──


def travel_retry_policy(spec: Mapping[str, Any] | None) -> RetryPolicy:
    """spec.travel.retry → 图级 RetryPolicy（app/agent/guards 单一解析面复用——
    fast/deep 同族；节缺失/字段非法/越界回落内置默认，guard 不抛）。"""
    return retry_policy_from_spec(spec, "travel")


def backoff_delay_s(policy: RetryPolicy, attempt_index: int) -> float:
    """退避 = initial_interval_s × backoff_factor^attempt；jitter 缺省开
    （fast_rewrite._backoff_delay 同款先例——§6.2 v1.3 写法）。"""
    base = policy.initial_interval_s * (policy.backoff_factor**attempt_index)
    return random.uniform(0, base) if policy.jitter else base


def is_retryable_failure(exc: BaseException) -> bool:
    """可重试判定：通道件 `retryable` 旗标（SourceCallError/AmapToolError 同名面）
    优先；无旗标按连接类/超时类类型集合（`is_connection_failure`——httpx transport
    族/asyncio 超时/MCP transport 断连）。ValueError/TypeError 族=编程错误恒不重试
    （registry 同判据）。"""
    flag = getattr(exc, "retryable", None)
    if isinstance(flag, bool):
        return flag
    return is_connection_failure(exc)


async def retry_with_backoff(
    coro_factory: Callable[[], Awaitable[Any]],
    policy: RetryPolicy,
    *,
    sleep: Callable[[float], Any] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    deadline: Any | None = None,
    is_retryable: Callable[[BaseException], bool] = is_retryable_failure,
) -> Any:
    """指数退避重试（registry.py :702 同源重试先例的指数化形态）。

    - 只重试 `is_retryable` 放行的失败（连接类/超时类/通道 retryable 旗标）；
      确定性失败即时上抛（零 sleep 零重试——registry「重试同样失败」口径）；
    - deadline-aware（guards.TurnDeadline 同款 duck 类型 `.can_attempt(cost)`）：
      重试尝试前查轮级剩余预算，不足即放弃重试上抛末次异常；
    - 耗尽（max_attempts 封顶）上抛末次异常。`sleep`/`clock` 为测试注入缝
      （单测断言退避序列值，生产恒 asyncio.sleep/time.monotonic）。
    """
    last: BaseException | None = None
    for attempt in range(max(1, policy.max_attempts)):
        if attempt:
            if deadline is not None and not deadline.can_attempt(
                policy.initial_interval_s
            ):
                break  # 预算门：放弃重试（先例——首试不受门控保证至少一次尝试）
            await sleep(backoff_delay_s(policy, attempt - 1))
        try:
            return await coro_factory()
        except asyncio.CancelledError:
            raise  # 取消非故障
        except Exception as exc:
            if not is_retryable(exc):
                raise
            last = exc
    raise last if last is not None else RuntimeError("retry loop exited without attempt")


# ── 五件之四：熔断（复用 registry.CircuitBreaker + mcp.json circuit 键）──


def breaker_from_entry(entry: Mapping[str, Any] | None) -> CircuitBreaker:
    """mcp.json per-source 条目 `circuit` 键 → CircuitBreaker（registry.bind 同款
    解析口径：max(1,int)/max(1.0,float)，缺失/非法回落缺省 3/60）。"""
    circuit = entry.get("circuit") if isinstance(entry, Mapping) else None
    circuit = circuit if isinstance(circuit, Mapping) else {}
    try:
        threshold = max(1, int(circuit.get("failure_threshold", _DEFAULT_FAILURE_THRESHOLD)))
    except (TypeError, ValueError):
        threshold = _DEFAULT_FAILURE_THRESHOLD
    try:
        cooldown = max(1.0, float(circuit.get("cooldown_s", _DEFAULT_COOLDOWN_S)))
    except (TypeError, ValueError):
        cooldown = _DEFAULT_COOLDOWN_S
    return CircuitBreaker(failure_threshold=threshold, cooldown_s=cooldown)


# ── 五件之五：调用上限（每工具每专家轮内计数）──


class ToolCallBudget:
    """轮内调用计数器（issued 面=唯一计账边界——每工具每专家轮内独立实例）。

    `limits` 消费 spec.travel.tool_limits（六键提案值：fliggy_search 10/amap_route 30/
    amap_poi 10/web_search 10/url_reader 15/travel_weather 5）；无上限键的工具 check
    恒放行（键席开放，后续扩键自动生效）。
    `check` 超限抛 TravelBudgetExhaustedError（message=固定引导注——零插值零
    payload 回显，`args` 形参仅签名占位明示「有入参也不回显」的纪律）。
    """

    def __init__(self, limits: Mapping[str, int] | None = None) -> None:
        self._limits: dict[str, int] = {}
        if isinstance(limits, Mapping):
            for name, value in limits.items():
                try:
                    limit = int(value)
                except (TypeError, ValueError):
                    continue  # 非法条目视同无上限（validator 之外运行面二道防线）
                if limit >= 1:
                    self._limits[str(name)] = limit
        self._counts: dict[str, int] = {}

    def limit_of(self, tool_name: str) -> int | None:
        """单工具上限（None=无上限键=不限）。"""
        return self._limits.get(tool_name)

    def count_of(self, tool_name: str) -> int:
        """已发起（放行）调用数。"""
        return self._counts.get(tool_name, 0)

    def check(self, tool_name: str, args: Mapping[str, Any] | None = None) -> None:
        """调用前门：达上限即拒绝（TravelBudgetExhaustedError，固定引导注）。"""
        limit = self._limits.get(tool_name)
        if limit is not None and self._counts.get(tool_name, 0) >= limit:
            raise TravelBudgetExhaustedError(BUDGET_EXHAUSTED_NOTE)

    def record(self, tool_name: str) -> int:
        """放行后计数 +1（物理外呼前调用——被拒调用零计数）。"""
        count = self._counts.get(tool_name, 0) + 1
        self._counts[tool_name] = count
        return count


class ToolCallLimitInterceptor:
    """langchain-mcp-adapters `ToolCallInterceptor` 实现（MCP 直载面调用上限）。

    挂载点=MultiServerMCPClient(tool_interceptors=[...])（registry.acquire_travel_tool
    消费）；拦截面=每次 MCP 物理调用。超限即短路：返回固定引导注 ToolMessage
    （`tool_call_id` 图内取 `request.runtime.tool_call_id`（langgraph ToolRuntime
    注入面，实证正确回填）、图外回落 `request.name` 恒非空），零物理外呼零异常——
    handler 不被调用即上游零流量（假体 session 探针实证）。

    **budget 引用重绑（双评 P1 修复）**：MCP 连接与工具对象按条目指纹进程级缓存
    （nacos §2「(server, 指纹) 复用」）——缓存命中时发放工厂携带的**新** budget
    interceptor 被丢弃、直载面仍挂首装实例：旧 budget 跨轮跨专家累积达上限后对
    所有后续消费者永久短路、新 budget 恒 0 计数（每工具每专家轮内计数失效）。
    `rebind_from` 由 registry 在缓存命中面调用（duck-typed，registry 不 import
    travel 面）——把首装实例的 budget 引用重绑到当前发放的 budget；计账唯一边界
    =发放面 wrapper（toolkit._guarded check+条件补记），本件只作短路兜底（check+
    record 同核不双计——wrapper 对 interceptor 已计数的调用零补记）。
    """

    def __init__(self, budget: ToolCallBudget) -> None:
        self.budget = budget

    def rebind_from(self, other: Any) -> None:
        """budget 引用重绑（registry 缓存命中面逐发放调用）：跟随当前发放的 budget。"""
        budget = getattr(other, "budget", None)
        if isinstance(budget, ToolCallBudget):
            self.budget = budget

    async def __call__(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        from langchain_core.messages import ToolMessage  # 局部导入：本模块不拖 langchain 面

        name = str(getattr(request, "name", "") or "")
        try:
            self.budget.check(name, getattr(request, "args", None))
        except TravelBudgetExhaustedError:
            runtime = getattr(request, "runtime", None)
            tool_call_id = str(getattr(runtime, "tool_call_id", "") or "") or name
            return ToolMessage(content=BUDGET_EXHAUSTED_NOTE, tool_call_id=tool_call_id)
        self.budget.record(name)  # 放行才计数（被拒调用零计数）
        return await handler(request)
