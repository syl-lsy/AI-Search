"""travel 工具发放工厂 build_travel_tools——批次 4 四专家消费的单一入口。

契约溯源（冻结，不改语义）：
- 立项 `travel-initiation-20261129.md` §3.2（四专家工具白名单）/ §3.5（工具层
  容错分层：单源失败降链、全断「未验证」行）/ OQ-13（天气链：**和风→高德→
  web_search→Tier「未验证」**，链序代码固定、不设 fallback_chain 热更键）；
- nacos-config.md §3 v1.77 `tool_limits`（每工具每专家轮内上限）/ `weather`
  三键（enabled/cache_ttl_s/forecast_days）/ `retry` 键族（指数退避）；
- deep `_build_contract_tools`（web_search/url_reader 消费面先例——registry
  search/read 双链 + B15 内容侧护栏 filter_candidates + `<external_content>`
  包裹）+ `_SubagentGate`（失败隔离归批次 4 节点层）。

组合形态（异步工厂——fliggy MCP 工具 schema 保真需在发放时完成装载，装载时机
沿 nacos §2「轮次启动时按当前快照实例化工具集」）：

    build_travel_tools(role, spec=轮内快照, ...)
      ├─ 白名单发放（guards.resolve_role_tools——立项 §3.2 表，越权面根本不发放）
      ├─ 调用上限（guards.ToolCallBudget——spec.travel.tool_limits；计账唯一边界=
      │   发放面 wrapper check+条件补记：fliggy MCP 直载面 interceptor 仅作短路
      │   兜底（budget 引用经 registry 缓存命中面逐发放重绑——双评 P1），wrapper
      │   对 interceptor 已计数的调用零补记防双计；其余 wrapper 工具在发放边界
      │   check+record 同位计数）
      ├─ 熔断（guards.breaker_from_entry——mcp.json per-source circuit 键；
      │   逻辑调用计账 B11 先例——开路探测不延长冷却）
      ├─ 三通道件：
      │   fliggy_search = registry.acquire_travel_tool（interceptor 挂载）+
      │       超时/退避/熔断包络 + **降级臂 web_search**（立项 §3.5 工具层-降级）
      │   amap_poi/amap_route = build_amap_tools(channel) + budget 边界计数
      │       （channel 缺席=同 schema、调用即结构化失败——发放形态稳定）
      │   travel_weather = 和风→高德两跳链（双跳失败 data_tier=unverified；
      │       web_search 摘要跳不在工具面——归批次 4 专家层）
      └─ registry 搜索链：web_search/url_reader（复用现有 search/read 双链，
          B15 filter_candidates + external_content 包裹）

注入缝（单测全 mock 零网络；生产缺省=registry/settings 装载路径）：fliggy_loader
（async () -> inner MCP tool | None）/ amap_channel（AmapChannel | None）/
qweather_client（QWeatherClient | None）/ registry+search_chain+read_chain /
breakers（外置熔断器覆盖）/ clock（熔断时间注入）/ sink（来源卡批次回调——
批次 4 SSE 供料，None=仅随工具文本返回）。

G3：spec.travel.enabled=false 关闸期本工厂不被任何图节点消费（批次 4 接线前置），
发放面无 import 期副作用、缺省快照（travel 三通道 enabled=false）下缺省 loader
全部回落 None——零装载零外呼。
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from langchain_core.tools import StructuredTool, tool

from app.agent.external_content import external_content, neutralize_content
from app.agent.safety.config import load_content_guard_config
from app.agent.safety.content_guard import filter_candidates
from app.agent.tools.registry import (
    CircuitBreaker,
    SearchChain,
    SearchChainUnavailable,
    ToolRegistry,
    _unwrap_mcp_content,
)
from app.agent.tools.url_reader import UrlRejectedError, read_via_chain
from app.agent.tools.travel import guards
from app.agent.tools.travel.amap import (
    AmapChannel,
    AmapToolError,
    _truncate_output,
    build_amap_tools,
)
from app.agent.tools.travel.guards import (
    BUDGET_EXHAUSTED_NOTE,
    ToolCallBudget,
    ToolCallLimitInterceptor,
    TravelBudgetExhaustedError,
    TravelGuardError,
    TravelToolRejectionError,
    breaker_from_entry,
    retry_with_backoff,
    travel_retry_policy,
)
from app.core.logger import redact_secret_query, sanitize_log_text

__all__ = [
    "FLIGGY_TOOL_NAME",
    "TravelToolRejectionError",
    "TravelToolset",
    "build_travel_tools",
    "ensure_issued_tool_role",
]

# ── 代码常量（与环境无关的纯逻辑值——配置三分法归代码层；工具名不进 mcp.json 键位）──

FLIGGY_TOOL_NAME = "fliggy_search"
AMAP_SOURCE = "amap"
QWEATHER_SOURCE = "qweather"
FLIGGY_SOURCE = "fliggy"
WEATHER_TOOL_NAME = "travel_weather"

#: 搜索链 top-k（deep WEB_SEARCH_TOP_K 同值；tools 不 import nodes——本地常量）
_TRAVEL_WEB_TOP_K = 5

#: url_reader 正文头窗（字符帽——快照全量口径归 registry.read 不截断，工具面窗口
#: 语义沿 deep url_reader「head 窗口在工具面做」同位；travel 无 spec 深窗键=常量）
_WEB_HEAD_CHARS = 8000

#: fliggy 降级标注（固定文本零插值——工具名/降级语义具名，无 payload 回显）
_FLIGGY_DEGRADED_NOTE = (
    "（系统注：fliggy 主源本次调用失败，已降级 web_search 通用搜索——以下结果"
    "未经预订源核验，标注为未验证后仅供该域参考。）"
)

#: 全断注（fliggy 败 + web_search 败——立项 §3.5「全断→未验证」的工具面入口）
_ALL_SOURCES_DOWN_NOTE = (
    "（系统注：fliggy 主源与 web_search 通用搜索当前均不可用——本域信息本轮"
    "未验证，请基于已有结果如实收尾并标注，不要编造。）"
)

#: 天气链信封（OQ-13 链序钉字：chain:qweather->amap；web_search 摘要跳=链末位，
#: 归批次 4 专家层——工具面不含）
_WEATHER_CHAIN_SOURCE = "chain:qweather->amap"
_WEATHER_CHAIN_NOTE = (
    "和风与高德两跳均失败（OQ-13 链序：和风→高德→web_search→Tier「未验证」）；"
    "web_search 摘要跳归批次 4 专家层执行——工具面不含。"
)
_WEATHER_AMAP_NOTE = "高德兜底仅境内城市、预报 4 天（OQ-13 兜底位如实降档）。"

#: 搜索/读取链空引导（deep _SEARCH_EMPTY_GUIDANCE/_READ_EMPTY_GUIDANCE 同族形态）
_SEARCH_EMPTY_NOTE = "（系统注：搜索链当前不可用，请基于已有信息继续并如实标注。）"
_READ_EMPTY_NOTE = "（系统注：读取链不可用——跳过读原文，仅基于搜索结果摘要继续。）"

#: 缺省装载超时回落（mcp.json per-source timeout_s 键缺失面；≡ 契约 §2 条目值
#: ——amap 30 由盘点验收 P2 修复轮对齐，首跑 12 漂移清偿）
_DEFAULT_FLIGGY_TIMEOUT_S = 30.0
_DEFAULT_AMAP_TIMEOUT_S = 30.0
_DEFAULT_QWEATHER_TIMEOUT_S = 10.0

#: fliggy 命令 → web_search 降级查询标签（确定性零 LLM 合成——探针「自校验后
#: 透传」同哲学：降级查询不依赖 CLI 信封内容）
_FLIGGY_COMMAND_LABELS: dict[str, str] = {
    "search-flight": "机票",
    "search-train": "火车票",
    "search-hotel": "酒店",
    "search-poi": "景点",
    "keyword-search": "",
    "ai-search": "",
    "search-marriott-hotel": "万豪酒店",
    "search-marriott-package": "万豪套餐",
}
_FLIGGY_QUERY_FIELDS: tuple[str, ...] = (
    "origin", "destination", "dest_name", "city_name", "keyword", "query",
    "key_words", "poi_name", "transfer_city", "dep_date", "check_in_date",
)


# ── 发放集 ──


@dataclass(frozen=True)
class TravelToolset:
    """单专家轮内发放集（工具表 + 计数器 + 熔断器——批次 4 专家装配消费面）。

    `deadline`：轮级预算门（guards.TurnDeadline duck 形态）——穿透工具层三处
    retry_with_backoff（双评 P2 资源耗尽面修复；None=不启用，批次 4 TurnRunner 供）。
    """

    role: str
    tools: list[Any]
    budget: ToolCallBudget
    breakers: dict[str, CircuitBreaker]
    issued: frozenset[str] = field(default_factory=frozenset)
    deadline: Any | None = None


def ensure_issued_tool_role(tool_obj: Any, role: str) -> None:
    """发放归属复核（白名单运行时二次门）：工具对象逃逸出所属发放集时拒绝。

    issued 工具对象携带 `travel_role` 属性（发放时标注）；消费侧（批次 4 装配/
    防御性接线）可用本函数核验归属——越权直接拒绝（TravelToolRejectionError，
    不桩化——立项 §3.5 白名单行）。
    """
    issued_role = (getattr(tool_obj, "metadata", None) or {}).get("travel_role")
    if issued_role != role:
        name = getattr(tool_obj, "name", "<unnamed>")
        raise TravelToolRejectionError(
            f"（系统注：{name} 发放归属为 {issued_role!r} 专家，不可复用进 {role} "
            "专家工具表（立项 §3.2 四专家各自独立工具表）——越权拒绝。）"
        )


# ── 工具重发（schema 保真）──


def _mark_role(tool_obj: Any, role: str) -> Any:
    """发放归属标注（BaseTool.metadata 扩展点——pydantic 模型面合法写法；
    `ensure_issued_tool_role` 白名单运行时二次门消费）。"""
    metadata = dict(getattr(tool_obj, "metadata", None) or {})
    metadata["travel_role"] = role
    tool_obj.metadata = metadata
    return tool_obj


def _reissue(inner: Any, coroutine: Callable[..., Any], *, role: str) -> Any:
    """同 name/description/args_schema 重发 inner 工具——guards 编排面包装。

    模型视角 schema 零变化（MCP 工具 36 参数面保真——探针约束①参数自校验可见）；
    发放归属标注在 `travel_role` 属性（白名单运行时二次门消费）。
    """
    args_schema = getattr(inner, "args_schema", None) or {
        "type": "object", "properties": {},
    }
    issued = StructuredTool(
        name=str(getattr(inner, "name")),
        description=str(getattr(inner, "description") or ""),
        args_schema=args_schema,
        coroutine=coroutine,
    )
    return _mark_role(issued, role)


def _text_from_mcp_result(raw: Any) -> str:
    """MCP 工具出参 → 文本（content blocks 解包 registry 先例；str 直返）。"""
    unwrapped = _unwrap_mcp_content(raw)
    if isinstance(unwrapped, str):
        return unwrapped
    return json.dumps(unwrapped, ensure_ascii=False, default=str)


def _wrap_channel_envelope(text: str, *, source: str) -> str:
    """通道信封出参包裹（lens③ 铁律——评审 P1 修复轮）：外部派生文本进模型上下文前
    经 neutralize_content 中性化 + `<external_content source=… type="web">` 包裹
    （`_run_web_search`/url_reader 先例同族，包裹格式单一事实源=
    app.agent.external_content）。上游携带的闭合/开标记实体化为惰性文本——提前
    闭合包裹会把指令文本抬升为提示词正文（§6.4.3 硬边界）。"""
    return external_content(neutralize_content(text), source=source, kind="web")


# ── registry 搜索链复用（web_search / url_reader）──


async def _run_web_search(
    query: str,
    *,
    registry: ToolRegistry | None,
    search_chain: SearchChain | None,
    guard_config: Any,
    sink: Callable[[list[dict[str, Any]]], None] | None,
) -> tuple[str, bool]:
    """搜索链执行核（issued web_search 工具与 fliggy 降级臂共享——单一实现）。

    返回（展示文本, 是否有结果）。B15 内容侧护栏：入册前逐候选注入扫描
    （drop 不占位——deep web_search 同款）；`<external_content>` 包裹铁律。
    """
    query = (query or "").strip()
    if not query:
        return "（系统注：query 不能为空，请给出检索词。）", False
    if registry is None or search_chain is None or not search_chain.sources:
        return _SEARCH_EMPTY_NOTE, False
    outcomes = await asyncio.gather(
        *(
            registry.search(query, source, top_k=_TRAVEL_WEB_TOP_K)
            for source in search_chain.sources
        ),
        return_exceptions=True,
    )
    candidates: list[dict[str, Any]] = []
    failed: list[str] = []
    for source, outcome in zip(search_chain.sources, outcomes):
        if isinstance(outcome, BaseException):
            failed.append(source)
            continue
        filtered, _errors = filter_candidates(outcome, guard_config, stage="search")
        candidates.extend(filtered)
    if sink is not None and candidates:
        sink(candidates)  # 批次 4 SSE 来源卡供料缝（None=仅随文本返回）
    if not candidates:
        return "（系统注：检索无结果，请调整检索词或基于已有信息继续。）", False
    lines = [
        f"[{index}] {str(item.get('title') or item.get('url'))}\n"
        f"URL: {item.get('url')}\n"
        f"摘要: {str(item.get('snippet') or '')[:300]}"
        for index, item in enumerate(candidates, start=1)
        if isinstance(item, Mapping) and isinstance(item.get("url"), str)
    ]
    text = "\n\n".join(lines)
    if failed:
        text += f"\n\n（系统注：部分搜索源失败（{','.join(failed)}），结果可能不全。）"
    return external_content(neutralize_content(text), source="web_search", kind="web"), True


def _make_web_search_tool(
    role: str,
    *,
    registry: ToolRegistry | None,
    search_chain: SearchChain | None,
    guard_config: Any,
    budget: ToolCallBudget,
    sink: Callable[[list[dict[str, Any]]], None] | None,
) -> Any:
    @tool("web_search")
    async def web_search(query: str) -> str:
        """Search the web for travel information (flights, hotels, attractions,
        dining, local conditions). 通用网络检索：返回带 URL/标题/摘要的结果列表，
        供交通/酒店/景点/美食域交叉核验与 fliggy 降级兜底使用。"""
        guards.ensure_role_tool(role, "web_search")
        try:
            budget.check("web_search", {"query": query})
        except TravelBudgetExhaustedError:
            return BUDGET_EXHAUSTED_NOTE  # 超限=固定引导注终态（零外呼、不抛穿）
        text, _ok = await _run_web_search(
            query, registry=registry, search_chain=search_chain,
            guard_config=guard_config, sink=sink,
        )
        budget.record("web_search")  # 放行后计数（无上限键=计数可见、check 恒放行）
        return text

    return _mark_role(web_search, role)


def _make_url_reader_tool(
    role: str,
    *,
    registry: ToolRegistry | None,
    read_chain: Any | None,
    spec: Mapping[str, Any] | None,
    budget: ToolCallBudget,
) -> Any:
    @tool("url_reader")
    async def url_reader(url: str) -> str:
        """Read a web page's main text by URL (depth verification for prices,
        opening hours, policies). 按 URL 读取正文（酒店政策/景点开放时间/预订条款
        等需要原文核验时使用）；返回正文头窗文本。"""
        guards.ensure_role_tool(role, "url_reader")
        url = (url or "").strip()
        if not url:
            return "（系统注：url 不能为空。）"
        try:
            budget.check("url_reader", {"url": url})
        except TravelBudgetExhaustedError:
            return BUDGET_EXHAUSTED_NOTE  # 超限=固定引导注终态（零外呼、不抛穿）
        if registry is None or read_chain is None or not getattr(read_chain, "sources", None):
            return _READ_EMPTY_NOTE  # 双断跳过读原文（nacos §2 v1.8 语义）
        budget.record("url_reader")
        # 读取统一收口 read_via_chain（url_reader.py 护栏面守卫——registry.read
        # 调用点⊆护栏面 AST 哨兵不变量；SSRF url_guard 逐源复验在彼处接线）
        try:
            text = await read_via_chain(url, spec, registry=registry, chain=read_chain)
        except UrlRejectedError:
            return "（系统注：url 被安全护栏拒绝——零物理读取，请改用其他来源。）"
        except Exception as exc:  # noqa: BLE001 —— 读取失败语义=跳过读原文（不抛穿）
            return (
                "（系统注：读取链全部源读取失败（"
                f"{sanitize_log_text(type(exc).__name__, limit=60)}）——跳过读原文。）"
            )
        head = text[:_WEB_HEAD_CHARS]
        suffix = (
            "\n\n（系统注：正文超长已截断（头窗），如需更多细节请缩小范围。）"
            if len(text) > _WEB_HEAD_CHARS
            else ""
        )
        return external_content(neutralize_content(head + suffix), source=url, kind="web")

    return _mark_role(url_reader, role)


# ── fliggy 通道（MCP 直载 + 降级臂 web_search）──


def _fliggy_fallback_query(command: str, args: Mapping[str, Any]) -> str:
    """降级查询合成（确定性零 LLM）：命令标签 + 文本/日期参数拼接。"""
    parts: list[str] = []
    label = _FLIGGY_COMMAND_LABELS.get(str(command), "")
    if label:
        parts.append(label)
    for key in _FLIGGY_QUERY_FIELDS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    return " ".join(parts)


def _make_fliggy_tool(
    role: str,
    inner: Any | None,
    *,
    budget: ToolCallBudget,
    breaker: CircuitBreaker,
    timeout_s: float,
    policy: Any,
    web_search_fn: Callable[[str], Awaitable[tuple[str, bool]]],
    clock: Callable[[], float],
    deadline: Any | None = None,
) -> Any:
    """fliggy_search 发放（主臂 MCP 直载 + 五件护栏 + 降级臂 web_search）。

    - 计数边界（双评 P1/P2 修复后口径）：**发放面 wrapper=唯一计账边界**——
      check 超限拒绝（被拒零计数）+ 放行后条件补记（interceptor 已计数的直载形态
      零补记防双计、无 interceptor 装载形态由本位承接）；MCP 直载面 interceptor
      仅作短路兜底且 budget 引用经 registry 缓存命中面逐发放重绑（guards.py
      `rebind_from`——旧 budget 跨轮累积永久短路的 P1 缺陷清偿）；
    - 轮级预算门（双评 P2）：`deadline`（guards.TurnDeadline duck 形态）穿透
      retry_with_backoff——重试尝试前查剩余预算，不足即放弃重试上抛末次异常
      （None 缺省=不启用，行为与既往逐字节一致）；
    - 熔断按逻辑调用计账（B11 先例：首试+退避重试收口记一次 success/failure）；
      **开路探测直入降级臂不记 failure**（半开探测成败由 record_* 定夺——开路期
      探测不延长冷却）；interceptor 超限拒绝=终态注**不计熔断不降链**；
    - 主臂失败（超时/通道异常/装载缺席）→ 降级臂 web_search（立项 §3.5 工具层-
      降级行，降级标注固定文本）；全断→「未验证」引导注。

    inner=None（装载缺席/凭证缺失/G3 关闸形态）：发放形态稳定、调用即降级臂。
    """

    async def _fallback(command: str, args: dict[str, Any], reason: str) -> str:
        note, ok = await web_search_fn(_fliggy_fallback_query(command, args))
        if not ok:
            return _ALL_SOURCES_DOWN_NOTE
        # 脱敏同族（安全 lens①）：reason 含上游派生文本（异常回显可能嵌完整装载 URL
        # `?key=…`）——先 redact_secret_query 掩盲区、后 sanitize_log_text 限长
        # （组合次序铁律：截断不得切进未掩码值）
        suffix = (
            f"（原因：{sanitize_log_text(redact_secret_query(reason), limit=120)}）"
            if reason
            else ""
        )
        return f"{_FLIGGY_DEGRADED_NOTE}{suffix}\n\n{note}"

    async def _guarded(**kwargs: Any) -> str:
        args: dict[str, Any] = kwargs
        command = str(args.get("command") or "")
        if inner is None:
            return await _fallback(command, args, "")
        if breaker.is_open(clock()):
            return await _fallback(command, args, "fliggy 熔断开路（本轮该源 unhealthy）")
        inner_tool = inner  # 窄化局部（None 已在前置分支排除——lambda 捕获面）
        try:
            budget.check(FLIGGY_TOOL_NAME, args)
        except TravelBudgetExhaustedError:
            return BUDGET_EXHAUSTED_NOTE  # 被拒调用零计数（check 在计账 try 外）
        accounted_before = budget.count_of(FLIGGY_TOOL_NAME)
        try:
            payload = await retry_with_backoff(
                lambda: guards.call_with_timeout(
                    lambda: inner_tool.ainvoke(args), timeout_s=timeout_s, label=FLIGGY_TOOL_NAME
                ),
                policy,
                clock=clock,
                deadline=deadline,
            )
            breaker.record_success(clock())
            return _wrap_channel_envelope(_text_from_mcp_result(payload), source=FLIGGY_SOURCE)
        except TravelBudgetExhaustedError:
            # 调用上限超限=终态注（不降链不记熔断——「引导用已有结果收尾」）
            return BUDGET_EXHAUSTED_NOTE
        except (TravelGuardError, AmapToolError) as exc:
            breaker.record_failure(clock())
            return await _fallback(command, args, str(exc))
        finally:
            # 计账唯一边界=发放面 wrapper（双评 P1/P2 修复）：
            # - 直载面 interceptor 已计数（budget 引用经 registry 缓存命中面逐发放
            #   重绑——物理尝试粒度，含重试）→ 本位零补记（防双计）；
            # - 无 interceptor 装载形态（注入假体 loader/非缺省 loader）→ 本位承接
            #   计数（issued 调用粒度）——上限两种形态都成立（P2 兜底形态成立化）。
            # 放行后计数（被拒零计数——check 已在 try 外）；取消/异常路径同计一次
            # （调用已发起）。
            if budget.count_of(FLIGGY_TOOL_NAME) == accounted_before:
                budget.record(FLIGGY_TOOL_NAME)

    if inner is not None:
        return _reissue(inner, _guarded, role=role)
    return _make_minimal_fliggy_tool(role, _guarded)


def _make_minimal_fliggy_tool(role: str, coroutine: Callable[..., Any]) -> Any:
    """装载缺席形态的最小声明面（command 单键——上游 36 参数面不可得；模型仍可
    表达查询意图并经降级臂获得 web_search 结果；装载恢复轮自动升格全参数面）。"""
    issued = StructuredTool(
        name=FLIGGY_TOOL_NAME,
        description=(
            "Search Fliggy travel inventory (flights/trains/hotels/POIs). "
            "当前装载为最小面：command 必填（search-flight/search-train/search-hotel/"
            "search-poi/keyword-search/ai-search/search-marriott-hotel/"
            "search-marriott-package），其余参数以字符串键携带（origin/destination/"
            "dep_date/dest_name/city_name 等）。"
        ),
        args_schema={
            "type": "object",
            "properties": {"command": {"type": "string", "description": "fliggy 命令名"}},
            "required": ["command"],
        },
        coroutine=coroutine,
    )
    return _mark_role(issued, role)


# ── amap 通道（issued wrapper 边界计数）──


class _UnavailableChannel:
    """amap 通道缺席的发放形态兜底：同 schema（build_amap_tools 构造面不变）、
    调用即结构化失败（AmapToolError——降级语义由消费方承担，amap.py 先例）。"""

    @staticmethod
    async def _reject(op: str) -> None:
        raise AmapToolError(
            f"amap 通道未启用（mcp.json amap.enabled=false 或凭证缺失）——{op} 不可用；"
            "请改用 web_search 并将该域信息标注为未验证",
            retryable=False,
        )

    async def poi(self, query: str, **kwargs: Any) -> dict[str, Any]:
        await self._reject("amap_poi")
        raise AssertionError  # 不可达（_reject 必抛）

    async def route(
        self,
        origin: str,
        destination: str,
        *,
        mode: str = "driving",
        origin_city: str | None = None,
        destination_city: str | None = None,
    ) -> dict[str, Any]:
        await self._reject("amap_route")
        raise AssertionError

    async def weather(self, city: str) -> dict[str, Any]:
        await self._reject("amap_weather")
        raise AssertionError


def _budgeted_amap_tool(
    inner: Any,
    *,
    role: str,
    budget: ToolCallBudget,
    policy: Any,
    clock: Callable[[], float],
    deadline: Any | None = None,
) -> Any:
    """amap issued wrapper：budget issued 边界计数（1:N 物理外呼不打穿 issued 语义）
    + 越权二次门 + retryable 退避（通道 AmapToolError.retryable 旗标消费）；
    `deadline` 轮级预算门穿透（双评 P2——重试前查剩余预算）。"""

    async def _guarded(**kwargs: Any) -> str:
        args: dict[str, Any] = dict(kwargs)
        name = str(getattr(inner, "name"))
        guards.ensure_role_tool(role, name)
        try:
            budget.check(name, args)
            budget.record(name)
            payload = await retry_with_backoff(
                lambda: inner.ainvoke(args), policy, clock=clock, deadline=deadline
            )
        except TravelBudgetExhaustedError:
            return BUDGET_EXHAUSTED_NOTE
        if isinstance(payload, str):
            return payload  # inner 工具出参（build_amap_tools 已包裹——不二次包裹）
        # 防御臂：inner 非文本出参（上游漂移形态）同包裹铁律——不裸放行
        return _wrap_channel_envelope(
            json.dumps(payload, ensure_ascii=False, default=str), source=AMAP_SOURCE
        )

    return _reissue(inner, _guarded, role=role)


# ── 天气链（和风→高德，双跳失败 data_tier=unverified）──


async def _qweather_forecast(qw: Any, city: str, days: int) -> dict[str, Any]:
    """和风单跳：geo_lookup → weather_daily（envelope 直传——客户端内部已结构化
    失败，零异常路径）。"""
    geo = await qw.geo_lookup(city)
    if geo.get("ok") is not True:
        return geo
    locations = (geo.get("payload") or {}).get("location")
    location_id = (
        locations[0].get("id")
        if isinstance(locations, list) and locations and isinstance(locations[0], Mapping)
        else None
    )
    if not location_id:
        return {
            "ok": False, "source": "qweather", "kind": "geo", "data_tier": "unverified",
            "error": {"category": "parse", "http_status": None, "message": "geo 结果缺 location id"},
            "fallback_hint": "amap",
        }
    return await qw.weather_daily(str(location_id), days)


def _make_weather_tool(
    role: str,
    *,
    spec: Mapping[str, Any] | None,
    qw_client: Any | None,
    amap_channel: Any | None,
    budget: ToolCallBudget,
    breakers: Mapping[str, CircuitBreaker],
    policy: Any,
    clock: Callable[[], float],
    resolve_weather_config: Callable[[Mapping[str, Any] | None], dict[str, Any]],
    deadline: Any | None = None,
) -> Any:
    @tool("travel_weather")
    async def travel_weather(city: str, days: int | None = None) -> str:
        """Weather forecast for a city (qweather primary, Amap fallback).

        和风主通道（境内+出境、7/15/30 天、uvIndex 推导）→ 高德兜底（仅境内 4 天）。
        链序代码固定（OQ-13 不设 fallback_chain 热更键）；双跳失败返回
        data_tier=unverified 结构化信封（web_search 摘要跳归批次 4 专家层）。

        Args:
            city (str, required): 城市名（境内或出境城市，如「东京」「杭州」）.
            days (int, optional): 预报天数（1~30；缺省=spec.travel.weather.forecast_days）.
        """
        guards.ensure_role_tool(role, "travel_weather")
        try:
            budget.check("travel_weather", {"city": city})
        except TravelBudgetExhaustedError:
            return BUDGET_EXHAUSTED_NOTE  # 超限=固定引导注终态（零外呼、不抛穿）
        budget.record("travel_weather")
        city = (city or "").strip()
        cfg = resolve_weather_config(spec)
        if not city:
            return json.dumps(
                {
                    "ok": False, "source": _WEATHER_CHAIN_SOURCE, "data_tier": "unverified",
                    "error": {"category": "param", "http_status": None, "message": "city 必填（城市名非空白）"},
                    "note": _WEATHER_CHAIN_NOTE,
                },
                ensure_ascii=False,
            )
        if not cfg["enabled"]:
            # G3 缺省关闸：enabled=false → disabled 信封零外呼（回退门=单键热更 true）
            return json.dumps(
                {
                    "ok": False,
                    "source": _WEATHER_CHAIN_SOURCE,
                    "data_tier": "unverified",
                    "error": {"category": "disabled", "http_status": None,
                              "message": "weather channel disabled (spec.travel.weather.enabled=false)"},
                    "note": "weather 通道总闸关闭——按未验证处理；打开=spec.travel.weather.enabled 热更。",
                },
                ensure_ascii=False,
            )
        try:
            days_eff = max(1, min(30, int(days))) if days is not None else int(cfg["forecast_days"])
        except (TypeError, ValueError):
            days_eff = int(cfg["forecast_days"])

        # ── 第一跳：和风（可用性=客户端在场 ∧ 熔断未开路——开路跳过不探测不延长冷却）──
        hop1_error: dict[str, Any]
        qw_breaker = breakers.get(QWEATHER_SOURCE)
        qw_open = qw_breaker is not None and qw_breaker.is_open(clock())
        if qw_client is None:
            hop1_error = {"category": "config", "http_status": None,
                          "message": "qweather 客户端缺席（mcp.json qweather.enabled=false"
                                     " 或 QWEATHER_API_URL/QWEATHER_API_KEY 凭证/指针缺失）"}
        elif qw_open:
            hop1_error = {"category": "circuit_open", "http_status": None,
                          "message": "qweather 熔断开路——本轮跳过"}
        else:
            try:
                envelope = await _qweather_forecast(qw_client, city, days_eff)
            except Exception as exc:  # noqa: BLE001 —— 客户端外异常（防御）转结构化失败
                envelope = {
                    "ok": False, "source": "qweather", "kind": "chain", "data_tier": "unverified",
                    "error": {"category": "network", "http_status": None,
                              "message": sanitize_log_text(redact_secret_query(exc), limit=160)},
                }
            if envelope.get("ok") is True:
                if qw_breaker is not None:
                    qw_breaker.record_success(clock())
                # 出参包裹（lens③ 铁律）：和风外部载荷（含 uvIndex 推导等上游派生
                # 文本）进模型上下文前统一包裹+中性化——param/disabled 两臂纯固定
                # 文本非外部内容，沿 web_search 系统注先例不包裹
                return _wrap_channel_envelope(
                    json.dumps(
                        {
                            "ok": True,
                            "source": "qweather",
                            "data_tier": "verified",
                            "payload": _truncate_output("payload", envelope.get("payload") or {}),
                            "provenance": envelope.get("provenance") or {"source": "qweather", "date": ""},
                            "fetched_at": envelope.get("fetched_at") or "",
                        },
                        ensure_ascii=False,
                    ),
                    source=QWEATHER_SOURCE,
                )
            if qw_breaker is not None:
                qw_breaker.record_failure(clock())
            hop1_error = dict(envelope.get("error") or {"category": "unknown"})

        # ── 第二跳：高德（可用性=真通道在场 ∧ 熔断未开路；_UnavailableChannel=缺席面）──
        # 熔断计账唯一收口=通道件 AmapChannel.call_raw（poi/route/weather 三用途同界，
        # 盘点验收 P2 修复轮——toolkit 不再重复记账防双计开路；静默失败与编程错误
        # 不记账沿 registry 先例）
        amap_breaker = breakers.get(AMAP_SOURCE)
        amap_usable = (
            amap_channel is not None
            and not isinstance(amap_channel, _UnavailableChannel)
            and not (amap_breaker is not None and amap_breaker.is_open(clock()))
        )
        if amap_usable and amap_channel is not None:
            channel_ref = amap_channel  # 窄化局部（lambda 捕获面）
            try:
                payload = await retry_with_backoff(
                    lambda: channel_ref.weather(city), policy, clock=clock, deadline=deadline
                )
                # 出参包裹（lens③ 铁律）：高德兜底外部载荷同和风臂
                return _wrap_channel_envelope(
                    json.dumps(
                        {
                            "ok": True,
                            "source": "amap",
                            "data_tier": "verified",
                            "payload": _truncate_output("payload", payload),
                            "provenance": {"source": "amap", "date": ""},
                            "note": _WEATHER_AMAP_NOTE,
                        },
                        ensure_ascii=False,
                    ),
                    source=AMAP_SOURCE,
                )
            except AmapToolError as exc:
                hop2_error = {"category": "channel", "http_status": None,
                              "message": sanitize_log_text(redact_secret_query(exc), limit=160)}
            except Exception as exc:  # noqa: BLE001
                hop2_error = {"category": "network", "http_status": None,
                              "message": sanitize_log_text(redact_secret_query(exc), limit=160)}
        elif amap_channel is None or isinstance(amap_channel, _UnavailableChannel):
            hop2_error = {"category": "unavailable", "http_status": None,
                          "message": "amap 通道缺席（未启用/凭证缺失）"}
        else:
            hop2_error = {"category": "circuit_open", "http_status": None,
                          "message": "amap 熔断开路——本轮跳过"}

        # ── 双跳失败：结构化失败形态 data_tier=unverified（web_search 摘要跳=批次 4）──
        # 出参包裹（lens③ 铁律）：error 两臂消息含上游派生文本（预警/异常回显）
        return _wrap_channel_envelope(
            json.dumps(
                {
                    "ok": False,
                    "source": _WEATHER_CHAIN_SOURCE,
                    "data_tier": "unverified",
                    "error": {"qweather": hop1_error, "amap": hop2_error},
                    "note": _WEATHER_CHAIN_NOTE,
                },
                ensure_ascii=False,
            ),
            source=_WEATHER_CHAIN_SOURCE,
        )

    return _mark_role(travel_weather, role)


# ── 缺省装载路径（生产装配；单测注入假体绕开）──


async def _default_fliggy_loader(
    mcp_snapshot: Mapping[str, Any] | None,
    registry: ToolRegistry | None,
    budget: ToolCallBudget,
) -> Any | None:
    """fliggy MCP 工具装载（G3 门：entry enabled != true → None 零装载）。

    装载期异常收口（盘点验收 P2 修复轮——安全 lens⑤ 发放形态稳定契约）：凭证/
    指针缺失（SearchChainUnavailable）与 MCP get_tools 裸异常（transport 断连/
    initialize 挂起族）一律降格缺席形态 None——降级臂承接，不穿出发放工厂。
    """
    servers = (mcp_snapshot or {}).get("servers") if isinstance(mcp_snapshot, Mapping) else None
    entry = servers.get(FLIGGY_SOURCE) if isinstance(servers, Mapping) else None
    if not isinstance(entry, Mapping) or entry.get("enabled") is not True:
        return None
    if registry is None or not hasattr(registry, "acquire_travel_tool"):
        return None
    try:
        return await registry.acquire_travel_tool(
            FLIGGY_SOURCE, tool_interceptors=[ToolCallLimitInterceptor(budget)]
        )
    except SearchChainUnavailable:
        return None  # 凭证/指针缺失——发放形态稳定（降级臂承接）
    except Exception:  # noqa: BLE001 —— 装载期裸异常同收口（CancelledError 非本族穿透）
        return None  # MCP get_tools 失败——发放形态稳定（降级臂承接）


async def _default_amap_channel(
    mcp_snapshot: Mapping[str, Any] | None,
    registry: ToolRegistry | None,
    breaker: CircuitBreaker,
    clock: Callable[[], float],
) -> AmapChannel | None:
    """amap 通道装载（G3 门同上；family→AmapChannel——amap.py 装载四约束在彼处）。

    装载期异常收口（安全 lens⑤ 同 fliggy 面）：SearchChainUnavailable（凭证/指针
    缺失）与 AmapLoadError 族裸异常（超时/白名单不齐/连接失败）一律降格缺席形态
    None——_UnavailableChannel 结构化失败承接，不穿出发放工厂。
    """
    servers = (mcp_snapshot or {}).get("servers") if isinstance(mcp_snapshot, Mapping) else None
    entry = servers.get(AMAP_SOURCE) if isinstance(servers, Mapping) else None
    if not isinstance(entry, Mapping) or entry.get("enabled") is not True:
        return None
    if registry is None or not hasattr(registry, "acquire_tool_family"):
        return None
    try:
        family = await registry.acquire_tool_family(AMAP_SOURCE)
    except SearchChainUnavailable:
        return None
    except Exception:  # noqa: BLE001 —— AmapLoadError 族装载期失败同收口
        return None  # 发放形态稳定（_UnavailableChannel 结构化失败承接）
    try:
        timeout_s = float(entry.get("timeout_s", _DEFAULT_AMAP_TIMEOUT_S))
    except (TypeError, ValueError):
        timeout_s = _DEFAULT_AMAP_TIMEOUT_S
    return AmapChannel(family, timeout_s=timeout_s, breaker=breaker, clock=clock)


def _default_qweather_client(
    mcp_snapshot: Mapping[str, Any] | None,
    spec: Mapping[str, Any] | None,
) -> Any | None:
    """qweather 客户端缺省构造（G3 门：entry enabled != true → None 零装载——双评
    P2 修复：与 fliggy/amap 同门，nacos §2 通用钉字「enabled=false 与熔断等价于该源
    本轮不装载」三源对称；凭证双指针在场才构造；缺省 G3=键关∧凭证缺→None）。"""
    from app.agent.tools.travel.qweather import QWeatherClient
    from app.core.config import mcp_settings

    servers = (mcp_snapshot or {}).get("servers") if isinstance(mcp_snapshot, Mapping) else None
    entry = servers.get(QWEATHER_SOURCE) if isinstance(servers, Mapping) else None
    if not isinstance(entry, Mapping) or entry.get("enabled") is not True:
        return None
    url = str(mcp_settings.qweather_api_url or "").strip()
    key = mcp_settings.qweather_api_key.get_secret_value().strip()
    if not url or not key:
        return None
    try:
        timeout_s = float((entry or {}).get("timeout_s", _DEFAULT_QWEATHER_TIMEOUT_S))
    except (TypeError, ValueError):
        timeout_s = _DEFAULT_QWEATHER_TIMEOUT_S
    cache_cfg = 600.0
    travel_section = (spec or {}).get("travel") if isinstance(spec, Mapping) else None
    weather_section = travel_section.get("weather") if isinstance(travel_section, Mapping) else None
    if isinstance(weather_section, Mapping):
        try:
            cache_cfg = float(weather_section.get("cache_ttl_s", 600.0))
        except (TypeError, ValueError):
            cache_cfg = 600.0
    return QWeatherClient(url, key, timeout_s=timeout_s, cache_ttl_s=cache_cfg)


def _resolve_weather_config(spec: Mapping[str, Any] | None) -> dict[str, Any]:
    """weather 三键解析（qweather.resolve_weather_config 转发——单一事实源）。"""
    from app.agent.tools.travel.qweather import resolve_weather_config as _resolve

    return _resolve(spec)


# ── 工厂入口 ──


async def build_travel_tools(
    role: str,
    *,
    spec: Mapping[str, Any] | None = None,
    registry: ToolRegistry | None = None,
    search_chain: SearchChain | None = None,
    read_chain: Any | None = None,
    mcp_snapshot: Mapping[str, Any] | None = None,
    fliggy_loader: Callable[[], Awaitable[Any | None]] | None = None,
    amap_channel: Any | None = None,
    qweather_client: Any | None = None,
    breakers: Mapping[str, CircuitBreaker] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sink: Callable[[list[dict[str, Any]]], None] | None = None,
    deadline: Any | None = None,
) -> TravelToolset:
    """travel 四专家工具发放工厂（批次 4 专家消费的单一入口）。

    角色 → 立项 §3.2 工具表子集发放；组合三通道件 + registry 搜索链 + 五件护栏 +
    两条降级链（fliggy→web_search、和风→高德——链序代码固定 OQ-13）。未知角色
    一律拒绝（ValueError）。异步：fliggy 装载（schema 保真）在发放时完成。

    `deadline`（双评 P2 资源耗尽面）：轮级预算门（guards.TurnDeadline duck 形态
    `.can_attempt(cost)`）穿透 fliggy 主臂/amap wrapper/天气第二跳三处
    retry_with_backoff——重试尝试前查剩余预算，不足即放弃重试；None 缺省=不启用
    （行为与既往逐字节一致，G3）；轮级 deadline 由批次 4 TurnRunner 供
    （nacos-config §3 travel.tool_limits 条已登记，v1.86）。
    """
    issued = guards.resolve_role_tools(role)  # 未知角色在此拒绝
    spec = spec if isinstance(spec, Mapping) else {}
    travel_section = spec.get("travel") if isinstance(spec, Mapping) else None
    limits: Mapping[str, Any] = {}
    if isinstance(travel_section, Mapping) and isinstance(travel_section.get("tool_limits"), Mapping):
        limits = travel_section["tool_limits"]
    budget = ToolCallBudget(limits)
    policy = travel_retry_policy(spec)
    guard_config = load_content_guard_config(spec)

    # per-source 熔断器（mcp.json circuit 键；外置覆盖=测试缝/批次 4 复用面）
    servers = (mcp_snapshot or {}).get("servers") if isinstance(mcp_snapshot, Mapping) else None
    breaker_map: dict[str, CircuitBreaker] = {}
    for source_name in (FLIGGY_SOURCE, AMAP_SOURCE, QWEATHER_SOURCE):
        entry = servers.get(source_name) if isinstance(servers, Mapping) else None
        breaker_map[source_name] = breaker_from_entry(entry if isinstance(entry, Mapping) else None)
    if breakers:
        breaker_map.update(breakers)  # 外置覆盖（测试注入/跨轮复用）

    def _entry_timeout(source: str, default: float) -> float:
        entry = servers.get(source) if isinstance(servers, Mapping) else None
        try:
            return float((entry or {}).get("timeout_s", default))
        except (TypeError, ValueError):
            return default

    tools: list[Any] = []

    # ── fliggy（主源：transport/hotel/attraction）──
    if FLIGGY_TOOL_NAME in issued:
        if fliggy_loader is not None:
            try:
                inner = await fliggy_loader()
            except Exception:  # noqa: BLE001 —— 注入装载体异常同收口（发放形态稳定）
                inner = None  # 降格缺席形态（最小面+降级臂承接），不穿出工厂
        else:
            inner = await _default_fliggy_loader(mcp_snapshot, registry, budget)

        async def web_search_fn(query: str) -> tuple[str, bool]:
            return await _run_web_search(
                query, registry=registry, search_chain=search_chain,
                guard_config=guard_config, sink=sink,
            )

        tools.append(
            _make_fliggy_tool(
                role, inner,
                budget=budget,
                breaker=breaker_map[FLIGGY_SOURCE],
                timeout_s=_entry_timeout(FLIGGY_SOURCE, _DEFAULT_FLIGGY_TIMEOUT_S),
                policy=policy,
                web_search_fn=web_search_fn,
                clock=clock,
                deadline=deadline,
            )
        )

    # ── amap（issued wrapper 边界计数；通道缺席=_UnavailableChannel 同 schema 兜底）──
    amap_names = issued & {"amap_poi", "amap_route"}
    resolved_channel = amap_channel
    if amap_names and resolved_channel is None:
        resolved_channel = await _default_amap_channel(
            mcp_snapshot, registry, breaker_map[AMAP_SOURCE], clock
        )
    if amap_names:
        channel_obj = resolved_channel if resolved_channel is not None else _UnavailableChannel()
        # _UnavailableChannel=duck-type 发放形态兜底（poi/route/weather 三方法面同型）
        # ——build_amap_tools 仅消费该三方法，边界按库契约放行（registry Connection
        # type: ignore 同族先例）
        for built in build_amap_tools(channel_obj):  # type: ignore[arg-type]
            name = str(getattr(built, "name"))
            if name not in amap_names:
                continue  # amap_weather 三件套不发放（天气链第二跳内部消费 channel）
            tools.append(
                _budgeted_amap_tool(
                    built, role=role, budget=budget, policy=policy, clock=clock, deadline=deadline
                )
            )

    # ── travel_weather（OQ-13 两跳链；发放面=attraction）──
    if WEATHER_TOOL_NAME in issued:
        qw = qweather_client
        if qw is None:
            qw = _default_qweather_client(mcp_snapshot, spec)
        tools.append(
            _make_weather_tool(
                role,
                spec=spec,
                qw_client=qw,
                amap_channel=resolved_channel,
                budget=budget,
                breakers=breaker_map,
                policy=policy,
                clock=clock,
                resolve_weather_config=_resolve_weather_config,
                deadline=deadline,
            )
        )

    # ── registry 搜索链（web_search / url_reader——现有双链复用）──
    if "web_search" in issued:
        tools.append(
            _make_web_search_tool(
                role, registry=registry, search_chain=search_chain,
                guard_config=guard_config, budget=budget, sink=sink,
            )
        )
    if "url_reader" in issued:
        tools.append(
            _make_url_reader_tool(
                role, registry=registry, read_chain=read_chain, spec=spec, budget=budget
            )
        )

    return TravelToolset(
        role=role, tools=tools, budget=budget, breakers=breaker_map,
        issued=issued, deadline=deadline,
    )
