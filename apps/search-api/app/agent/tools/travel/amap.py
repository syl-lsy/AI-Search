"""高德地图 MCP 客户端（travel 批次 3——REQ-079/M8/ADR-026，冲突引擎实测数据源 +
前端打点坐标供给）。

契约溯源（冻结，不改语义）：
- nacos-config.md §2 v1.77 `amap` 条目：transport=`http`（**装载期映射 adapters
  `streamable_http`——勿照抄契约字面值直传**）、`AMAP_MCP_URL`/`AMAP_WEB_KEY`
  指针（高德 **Web 服务 key**，与前端 JS API key 两类）、timeout_s=30（契约 §2 条目
  钉值——盘点验收 P2 修复轮对齐，per-source 既有键形态复用）、enabled=false 灰度（翻键=用户动作）；
- 探针实证（`docs/research/travel-probe-amap-qweather-20261226.md` §探针②）：
  streamable_http 主形态 2/2 轮装载 15 工具、四探针 P50 0.38~0.60s、GCJ-02 原生；
- 工具名→三用途映射（立项 §3.2）：`amap_poi`=text_search/around_search→search_detail
  二跳（text/around 出 id、detail 出坐标+评分+开放时间+门票订购）；`amap_route`=
  direction_driving（**地址先 maps_geo 转坐标再进 direction——GCJ-02 前置**；
  可选 city 上下文限定地理编码范围——联调缺陷修复 2026-12-30：歧义地址跨城
  错位〔「西湖风景名胜区」→漳州湾 1037km 错误路线〕）+
  distance（family 原始面，冲突引擎批量测距直用）；`amap_weather`=weather（仅境内
  4 天——兜底链第二位：和风→高德→web_search→Tier「未验证」）；transit/walking/
  bicycling=**扩展位注册不实装**（AMAP_ROUTE_MODES 登记、调用明确失败零外呼）。

**包装层四约束**（探针报告 §确认与修正 4 逐条落地）：
1. **显式超时包络**：MCP 客户端默认无超时（无 key/错 key 时 initialize 挂起形态）——
   `load_amap_family` 与单调用两路均 `asyncio.timeout` 包络，取值消费 mcp.json
   per-source `timeout_s` 键（键形态复用不新增键型），失败快速上报不拖轮启动；
2. **静默失败后处理**：错参数不抛异常不置旗标、text 以「API 调用失败：」前缀返回
   （探针实测形态）——`_normalize_amap_payload` 前缀判错 + JSON 解析失败即失败，
   不许静默透传；
3. **initialize 期 stderr parse 噪音**（infocode 10001 帧 ×2）属预期自愈不判失败——
   成败唯一判据=`get_tools()` 是否返回工具集（本件零 stderr 解析路径）；
4. **key 在 URL query 串脱敏盲区**：装载 URL=`AMAP_MCP_URL?key=AMAP_WEB_KEY`
   （key 走 query 非 header）——异常消息/日志一律经 `_sanitize_error_text`
   （键值字面替换 + `log_record.redact_secret_query` query 盲区掩码 +
   `sanitize_log_text` 控制符剥离限长；**先掩码后截断**防部分泄漏）；
   **异常链深脱敏**（双评 P2）：`__cause__`/`original` 两面挂
   `log_record.sanitized_cause` 替代件（类型名+脱敏消息——原始异常对象零保留，
   traceback 级日志零泄漏）。

registry 集成：`ToolRegistry.acquire_tool_family("amap")`（多工具源族扩展位）缓存/
指纹/凭证门复用，装载本体委托本模块；白名单子集暴露（15 工具仅 7 件入 family）。
熔断/超时复用 registry `guarded_source_call`（schema_guard 双向 + B11 逻辑调用
计账先例）；静默失败=上游入参拒绝（编程错误族）**不进熔断**，超时/传输/出参
畸形计熔断一次。

全件零网络依赖默认注入（`client_factory`/`resolve_pointer` 测试缝），单测全 mock；
真链联调归 integration（凭证缺失一律 skip——AMAP_WEB_KEY 用户前置动作 OQ-3）。
"""

import asyncio
import json
import re
import time
from collections.abc import Callable
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import BaseModel
from langchain_core.tools import tool
from langchain_mcp_adapters.client import MultiServerMCPClient

from app.agent.external_content import external_content, neutralize_content
from app.agent.tools.registry import CircuitBreaker, SourceCallError, _unwrap_mcp_content, guarded_source_call
from app.core.logger import redact_secret_query, sanitize_log_text, sanitized_cause

__all__ = [
    "AMAP_ALL_TOOLS",
    "AMAP_EXPOSED_TOOLS",
    "AMAP_FAILURE_PREFIX",
    "AMAP_ROUTE_EXTENSION_TOOLS",
    "AMAP_ROUTE_IMPLEMENTED_MODES",
    "AMAP_ROUTE_MODES",
    "AMAP_SOURCE",
    "AmapChannel",
    "AmapLoadError",
    "AmapToolError",
    "DEFAULT_AMAP_TIMEOUT_S",
    "MAX_OUTPUT_FIELD_CHARS",
    "MAX_OUTPUT_ITEMS",
    "MAX_OUTPUT_URL_CHARS",
    "build_amap_connection",
    "build_amap_tools",
    "load_amap_family",
]

# ── 代码常量（与环境无关的纯逻辑值——配置三分法归代码层；工具名不进 mcp.json
#    键位——nacos-config §2「键位不含工具名」先例，SEARCH_TOOL_NAMES 同款）──

AMAP_SOURCE = "amap"

#: 探针实测 15 工具全清单（两 transport 形态一致；上游漂移须复测后钉正）
AMAP_ALL_TOOLS: tuple[str, ...] = (
    "maps_geo",
    "maps_regeocode",
    "maps_text_search",
    "maps_around_search",
    "maps_search_detail",
    "maps_direction_driving",
    "maps_direction_transit_integrated",
    "maps_direction_walking",
    "maps_direction_bicycling",
    "maps_distance",
    "maps_weather",
    "maps_ip_location",
    "maps_schema_personal_map",
    "maps_schema_navi",
    "maps_schema_take_taxi",
)

#: 三用途白名单子集（15 工具仅此 7 件装载/透出——非全量透出；扩展位不装载）
AMAP_EXPOSED_TOOLS: tuple[str, ...] = (
    "maps_geo",
    "maps_text_search",
    "maps_around_search",
    "maps_search_detail",
    "maps_direction_driving",
    "maps_distance",
    "maps_weather",
)

#: 路径规划扩展位（注册不实装——批次 4+ 扩容=白名单增列+AMAP_ROUTE_IMPLEMENTED_MODES
#: 增值+实装分支，本批调用明确失败零外呼）
AMAP_ROUTE_EXTENSION_TOOLS: tuple[str, ...] = (
    "maps_direction_transit_integrated",
    "maps_direction_walking",
    "maps_direction_bicycling",
)

#: 路径规划 mode 注册表（mode → MCP 工具名；四值全注册、实装仅 driving）
AMAP_ROUTE_MODES: dict[str, str] = {
    "driving": "maps_direction_driving",
    "transit": "maps_direction_transit_integrated",
    "walking": "maps_direction_walking",
    "bicycling": "maps_direction_bicycling",
}

#: 实装 mode 值域（MVP=driving；立项 §3.2「扩展位 transit/walking/bicycling 注册不实装」）
AMAP_ROUTE_IMPLEMENTED_MODES: frozenset[str] = frozenset({"driving"})

#: 静默失败判错前缀（探针实测：错参数不抛异常、text=`API 调用失败：INVALID_PARAMS`）
AMAP_FAILURE_PREFIX = "API 调用失败："

#: 装载/调用缺省超时（mcp.json `timeout_s` 键缺失回落；≡ 契约 §2 amap 条目钉值 30
#: ——盘点验收 P2 修复轮对齐；探针实测装载 0.3~0.4s、调用 P50 0.38~0.60s）
DEFAULT_AMAP_TIMEOUT_S: float = 30.0

#: 二跳 detail 上限（探针风险注「travel 轮内高德调用控制在必要二跳，不并发轰炸」）
_POI_DETAIL_LIMIT_MAX = 10
_DEFAULT_POI_DETAIL_LIMIT = 5

#: 出参体量帽（盘点验收 P2 修复轮——安全 lens③：上游超大列表/长散文直透模型上下文
#: 面收口；形态对齐 fliggy wrapper cap 同族——列表条目帽 10、字符串值帽 400、
#: URL/图片键豁免保真〔截断链接=坏预订/展示入口〕；键名含标记子串即豁免，
#: `photo` 为高德 detail 键集实测面）
MAX_OUTPUT_ITEMS: int = 10
MAX_OUTPUT_FIELD_CHARS: int = 400
MAX_OUTPUT_URL_CHARS: int = 2000  # URL/图片键宽帽（残余 #11——豁免保真+体量兜底兼得）
_OUTPUT_PRESERVE_MARKERS: tuple[str, ...] = ("url", "pic", "photo")

#: GCJ-02 坐标串形态（`lng,lat`——直用判据；地址文本走 geo 前置）
_COORD_RE = re.compile(r"^-?\d{1,3}(?:\.\d+)?,-?\d{1,3}(?:\.\d+)?$")

#: 秘密掩码 token（log_record/qweather 同形可见约定）
_SECRET_MASK = "***"


class AmapLoadError(Exception):
    """装载失败（指针缺失/transport 非法/超时/连接异常/白名单不齐）——快速上报
    不拖轮启动；消息与 `__cause__` 链均已深脱敏（key 值零泄漏——含 traceback 级）。"""


class AmapToolError(Exception):
    """调用失败（静默失败前缀/JSON 解析失败/超时/传输异常/出参畸形）——不静默透传。

    `retryable` 镜像 registry `SourceCallError` 分类（连接类/超时类=True）；静默
    失败=上游入参拒绝（编程错误族）恒 False；`original`/`__cause__` 两面挂
    「类型名 + 脱敏消息」深脱敏替代件（双评 P2——原始异常对象零保留：原始异常
    str 可能内嵌完整装载 URL `?key=<真值>`，traceback 级日志零泄漏；类型名与
    非密钥文本保留供诊断）。
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        original: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.original = original


def _sanitize_error_text(raw: Any, *, secret: str = "", limit: int = 300) -> str:
    """对外文本净化（脱敏盲区单一收口）：键值字面替换（在手时）→ URL query 盲区
    掩码（`log_record.redact_secret_query`——键值不在手也按参数名形态掩）→ 控制符
    剥离与限长（`sanitize_log_text`）。**次序铁律：先掩码后截断**（截断不得切进
    未掩码值——防部分泄漏）。"""
    text = str(raw) if raw else ""
    if secret:
        text = text.replace(secret, _SECRET_MASK)
    return sanitize_log_text(redact_secret_query(text), limit=limit)


def build_amap_connection(url: str, key: str) -> dict[str, Any]:
    """装载连接构造（mcp.amap.com 形态）：契约 `http` → adapters `streamable_http`
    映射 + key 注入 URL query 串（**非 Authorization header**——探针定案形态）。

    AMAP_MCP_URL 既有 query 键保留；auth 指针 key 权威（同键覆盖——.env URL 值
    零内嵌 key 形态，契约 §2「值只能是指针」）。scheme 白名单 http/https + 主机
    必填（searxng_mcp 受信配置值同口径——URL 为运维 .env 配置值非用户输入）。
    """
    url = (url or "").strip()
    key = (key or "").strip()
    if not url:
        raise AmapLoadError("amap 连接指针缺失（AMAP_MCP_URL 空）——.env 补配后重启")
    if not key:
        raise AmapLoadError("amap 凭证缺失（AMAP_WEB_KEY 空）——key 只进 .env，禁止字面量")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AmapLoadError(
            f"AMAP_MCP_URL 非法（scheme 白名单 http/https + 主机必填，得 {parsed.scheme or '<空>'}）"
        )
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query["key"] = key  # auth 指针权威（同键覆盖）
    composed = urlunparse(parsed._replace(query=urlencode(query)))
    return {"transport": "streamable_http", "url": composed}


async def load_amap_family(
    entry: Mapping[str, Any],
    *,
    resolve_pointer: Callable[[str], str],
    timeout_s: float | None = None,
    client_factory: Callable[[Mapping[str, Mapping[str, Any]]], Any] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """装载三用途白名单工具族（registry `acquire_tool_family` 委托本体）。

    四约束落地：①显式超时包络（`timeout_s` 显式值 > 条目 `timeout_s` 键 > 缺省 30；
    ≤0 回落缺省）+ 失败快速上报（AmapLoadError，不拖轮启动）；②白名单不齐=失败
    （带实测清单——同 registry「未暴露搜索工具」先例）；③initialize 期 stderr
    parse 噪音属预期（零 stderr 解析路径——以 get_tools() 返回为唯一成败判据）；
    ④异常消息全量脱敏（key 值在手字面替换 + query 盲区掩码）。

    返回 (client, family)——client 供 registry 指纹缓存；family 仅白名单子集
    （15 工具非全量透出）。`client_factory`/`resolve_pointer` 为测试缝（生产=
    MultiServerMCPClient / registry._resolve_pointer）。
    """
    entry = entry if isinstance(entry, Mapping) else {}
    transport = str(entry.get("transport") or "")
    if transport == "http":
        wire_transport = "streamable_http"  # 契约字面值 → adapters 装载期映射
    elif transport == "sse":
        wire_transport = "sse"  # 探针回退形态透传（streamable_http 定案主形态、SSE 留回退）
    else:
        raise AmapLoadError(
            f"amap 装载仅支持契约 http（映射 streamable_http）/sse 回退形态，得 {transport or '<空>'}"
        )
    url_env = str(entry.get("url_env") or "AMAP_MCP_URL")
    auth_env = str(entry.get("auth") or "AMAP_WEB_KEY")
    url = resolve_pointer(url_env).strip()
    key = resolve_pointer(auth_env).strip()
    connection = build_amap_connection(url, key)  # 指针缺失/非法 → AmapLoadError 快速失败
    connection["transport"] = wire_transport
    factory = client_factory or MultiServerMCPClient
    try:
        # Connection 为 adapters 的 TypedDict 形态（运行期即 dict）——构造边界按库契约放行
        # （registry.py _acquire_tool 同款 type: ignore 先例）
        client = factory({AMAP_SOURCE: connection})  # type: ignore[arg-type]
    except Exception as exc:
        raise AmapLoadError(
            f"amap MCP 客户端构造失败：{_sanitize_error_text(exc, secret=key)}"
        ) from sanitized_cause(exc, secret=key)

    envelope = (
        float(timeout_s)
        if timeout_s is not None
        else float(entry.get("timeout_s", DEFAULT_AMAP_TIMEOUT_S))
    )
    if envelope <= 0:
        envelope = DEFAULT_AMAP_TIMEOUT_S  # 非法值回落缺省（灰度安全）
    try:
        async with asyncio.timeout(envelope):
            tools = await client.get_tools()
    except TimeoutError as exc:
        raise AmapLoadError(
            f"amap MCP 装载超时（{envelope:g}s）——无 key/错 key 时 initialize 挂起形态"
            "（MCP 客户端默认无超时）；检查 AMAP_MCP_URL/AMAP_WEB_KEY 与网络"
        ) from sanitized_cause(exc, secret=key)
    except Exception as exc:
        raise AmapLoadError(
            f"amap MCP 装载失败：{_sanitize_error_text(exc, secret=key)}"
        ) from sanitized_cause(exc, secret=key)

    by_name = {
        name: instance
        for name, instance in (
            (getattr(item, "name", None), item) for item in tools
        )
        if isinstance(name, str) and name
    }
    missing = [name for name in AMAP_EXPOSED_TOOLS if name not in by_name]
    if missing:
        raise AmapLoadError(
            f"amap MCP 未暴露白名单工具 {missing}"
            f"（实测清单：{sorted(by_name)}）——上游 15 工具面漂移须按探针报告复测后钉正"
        )
    family = {name: by_name[name] for name in AMAP_EXPOSED_TOOLS}  # 白名单子集暴露
    return client, family


def _normalize_amap_payload(raw: Any) -> dict[str, Any]:
    """amap 出参归一（guarded_source_call normalize 位——畸形=同失败处置）。

    MCP 双层包裹解包（registry `_unwrap_mcp_content` 同族复用）→ 静默失败前缀
    判错（探针形态：不抛异常不置旗标——**不许静默透传**）→ JSON 解析失败即失败
    → 对象形态校验。静默失败经 `_AmapSilentFailure` 哨兵承载（计账面=上游入参
    拒绝/编程错误族，不进熔断）。
    """
    unwrapped = _unwrap_mcp_content(raw)
    if isinstance(unwrapped, Mapping):
        return dict(unwrapped)
    if not isinstance(unwrapped, str):
        raise ValueError("amap 出参非 MCP text 块形态（[{type:text,text:...}]）")
    stripped = unwrapped.strip()
    if stripped.startswith(AMAP_FAILURE_PREFIX):
        raise _AmapSilentFailure(f"上游静默失败文本：{stripped[:120]}")
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise ValueError(f"amap 出参非 JSON（解析失败 pos={exc.pos}）") from exc
    if not isinstance(payload, Mapping):
        raise ValueError("amap 出参 JSON 非对象形态")
    return dict(payload)


class _AmapSilentFailure(ValueError):
    """amap 静默失败哨兵（探针形态 text「API 调用失败：」前缀）——计账面=上游
    入参拒绝（编程错误族），不进熔断（registry「入参校验失败=编程错误」先例）。"""


class _AmapRawArgs(BaseModel):
    """amap 调用入参边界（guarded_source_call schema_guard 入参位）。

    extra=allow：各 maps_* 工具入参由本件调用面程序构造（真实约束=白名单校验 +
    各包装方法的显式校验，非本模型字段面）——searxng `_SearchArgs` extra=allow 同款。
    """

    model_config = {"extra": "allow"}


class AmapChannel:
    """高德通道调用面（三用途映射 + 静默失败后处理 + 熔断计账）。

    构造于装载成功后（family=白名单子集 raw MCP 工具映射）；`timeout_s` 同源
    mcp.json 条目 `timeout_s` 键（装载/调用同值消费）；breaker=registry 同款
    CircuitBreaker（travel 专家面独立于搜索链熔断）。
    """

    def __init__(
        self,
        family: Mapping[str, Any],
        *,
        timeout_s: float,
        breaker: CircuitBreaker | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not isinstance(family, Mapping):
            raise ValueError("family 须为 Mapping（name→raw MCP tool）")
        missing = [name for name in AMAP_EXPOSED_TOOLS if name not in family]
        if missing:
            raise ValueError(
                f"amap 工具族缺白名单工具：{missing}（装载白名单校验后仍缺=编程错误）"
            )
        self._family = dict(family)
        self._timeout_s = float(timeout_s)
        self.breaker = breaker if breaker is not None else CircuitBreaker(failure_threshold=3, cooldown_s=60.0)
        self._clock = clock

    async def call_raw(self, name: str, args: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """白名单内 raw MCP 工具 guarded 调用（超时包络 + 出参判错 + 熔断计账）。

        计账语义（B11 逻辑调用收口先例）：成功计 success；超时/传输/出参畸形计
        failure 一次；**静默失败（上游入参拒绝）零熔断计账**—— AmapToolError
        上抛（不静默透传），消息已脱敏。
        """
        if name not in AMAP_EXPOSED_TOOLS:
            raise ValueError(
                f"{name} 不在 amap 白名单（{sorted(AMAP_EXPOSED_TOOLS)}）——装载面未暴露，不透传"
            )
        instance = self._family[name]
        call_args = dict(args or {})
        try:
            payload = await guarded_source_call(
                invoke=lambda payload_args: instance.ainvoke(payload_args),
                args_model=_AmapRawArgs,
                args=call_args,
                normalize=_normalize_amap_payload,
                breaker=self.breaker,
                timeout_s=self._timeout_s,
                clock=self._clock,
                record_circuit=False,  # 逻辑调用计账在本方法收口
            )
        except SourceCallError as exc:
            if isinstance(exc.original, _AmapSilentFailure):
                # isinstance 判定在原始对象上先行；original/__cause__ 两面挂脱敏替代件
                cause = sanitized_cause(exc.original)
                raise AmapToolError(
                    f"amap {name} 调用失败（静默失败形态）：{_sanitize_error_text(exc.original)}",
                    retryable=False,
                    original=cause,
                ) from cause
            self.breaker.record_failure(self._clock())
            # 异常链深脱敏（双评 P2 安全 lens①）：原始异常 str 可能内嵌完整装载 URL
            # （`?key=<真值>` query 盲区）——original/__cause__ 两面挂「类型名+脱敏
            # 消息」替代件，traceback 级日志（logger.exception 标准形态）键值零泄漏；
            # retryable 旗标本件已镜像，不依赖原始对象。
            cause = sanitized_cause(exc)
            raise AmapToolError(
                f"amap {name} 调用失败：{_sanitize_error_text(exc)}",
                retryable=exc.retryable,
                original=cause,
            ) from cause
        self.breaker.record_success(self._clock())
        return payload

    # ---- 三用途映射（立项 §3.2；探针 §工具名→三用途映射）----

    async def poi(
        self,
        query: str,
        *,
        city: str | None = None,
        around_location: str | None = None,
        radius: int | None = None,
        detail_limit: int = _DEFAULT_POI_DETAIL_LIMIT,
    ) -> dict[str, Any]:
        """amap_poi：text/around 搜索 → detail 二跳补坐标（探针二跳形态）。

        - 带 `around_location`（GCJ-02 坐标）→ `maps_around_search`（radius 透传）；
          否则 `maps_text_search`（city 可选）；
        - 二跳：列表项无 location（探针实测键集锁死）——取前 `detail_limit` 条
          （帽 {_POI_DETAIL_LIMIT_MAX}）并发 `maps_search_detail` 补
          坐标/评分/开放时间/门票订购；单条 detail 失败=该条目显式 `detail_error`
          标注（非静默），其余条目正常合并；
        - text 层缺 pois 结果集（畸形形态）→ AmapToolError；零结果=合法空集。
        """
        query = (query or "").strip()
        if not query:
            raise ValueError("query 必填（POI 检索词非空白）")
        try:
            limit = max(0, min(int(detail_limit), _POI_DETAIL_LIMIT_MAX))
        except (TypeError, ValueError):
            limit = _DEFAULT_POI_DETAIL_LIMIT
        anchor = (around_location or "").strip()
        if anchor:
            around_args: dict[str, Any] = {"keywords": query, "location": anchor}
            if radius:
                around_args["radius"] = radius
            payload = await self.call_raw("maps_around_search", around_args)
        else:
            text_args: dict[str, Any] = {"keywords": query}
            if city and str(city).strip():
                text_args["city"] = str(city).strip()
            payload = await self.call_raw("maps_text_search", text_args)
        pois = payload.get("pois")
        if not isinstance(pois, list):
            raise AmapToolError(
                "amap_poi 出参缺 pois 结果集（畸形形态=同失败处置）", retryable=False
            )
        merged = [dict(item) for item in pois if isinstance(item, Mapping)]
        targets = [
            (index, entry)
            for index, entry in enumerate(merged)
            if isinstance(entry.get("id"), str) and entry["id"].strip()
        ][:limit]
        if targets:
            outcomes = await asyncio.gather(
                *(self.call_raw("maps_search_detail", {"id": entry["id"]}) for _, entry in targets),
                return_exceptions=True,
            )
            for (index, entry), outcome in zip(targets, outcomes):
                if isinstance(outcome, BaseException):
                    merged[index]["detail_error"] = _sanitize_error_text(outcome, limit=120)
                    continue
                merged[index].update(outcome)
        return {"pois": merged}

    async def route(
        self,
        origin: str,
        destination: str,
        *,
        mode: str = "driving",
        origin_city: str | None = None,
        destination_city: str | None = None,
    ) -> dict[str, Any]:
        """amap_route：路径规划（driving 实装；transit/walking/bicycling 扩展位注册
        不实装——明确失败零外呼）。

        **GCJ-02 前置**（评审 F13）：origin/destination 为 GCJ-02 坐标（`lng,lat`）
        直用；地址文本先 `maps_geo` 转坐标再进 direction——探针实测坐标系
        （望京SOHO 116.470293,39.996171 落点正确）。出参回填 origin/destination
        坐标与 mode（前端打点同坐标系零转换损耗——立项 §3.3 坐标口径）。

        **city 上下文**（联调缺陷修复 2026-12-30）：`origin_city`/`destination_city`
        可选——地址文本端随其所属城市进 `maps_geo` 的 `city` 参数（限定地理编码
        搜索范围）；探针两次复现「西湖风景名胜区」无 city 约束 → 漳州湾错位坐标
        → direction 产 1037km 错误路线（冲突引擎规则 4 实测数据源正确性风险）。
        坐标端不受影响（直用零 geo）；空白值=未提供（poi city 同判据）。
        """
        origin = (origin or "").strip()
        destination = (destination or "").strip()
        if not origin or not destination:
            raise ValueError("origin/destination 必填（GCJ-02 坐标或地址文本）")
        if mode not in AMAP_ROUTE_MODES:
            raise AmapToolError(
                f"路径规划 mode 非法（注册值域 {sorted(AMAP_ROUTE_MODES)}）", retryable=False
            )
        if mode not in AMAP_ROUTE_IMPLEMENTED_MODES:
            raise AmapToolError(
                f"路径规划 mode={mode} 为扩展位注册未实装（MVP 仅 driving；"
                "批次 4+ 扩容=白名单增列+实装分支）",
                retryable=False,
            )
        origin_coord = await self._ensure_coord(origin, city=origin_city)
        destination_coord = await self._ensure_coord(destination, city=destination_city)
        payload = await self.call_raw(
            AMAP_ROUTE_MODES[mode],
            {"origin": origin_coord, "destination": destination_coord},
        )
        result = dict(payload)
        result["origin"] = origin_coord
        result["destination"] = destination_coord
        result["mode"] = mode
        return result

    async def weather(self, city: str) -> dict[str, Any]:
        """amap_weather：高德天气（仅境内 4 天——兜底链第二位：和风→高德→
        web_search→Tier「未验证」；降级链编排归护栏集成轮/批次 4）。"""
        city = (city or "").strip()
        if not city:
            raise ValueError("city 必填（高德天气仅境内城市）")
        payload = await self.call_raw("maps_weather", {"city": city})
        if "forecasts" not in payload:
            raise AmapToolError(
                "amap_weather 出参缺 forecasts（畸形形态=同失败处置）", retryable=False
            )
        return payload

    async def _ensure_coord(self, value: str, *, city: str | None = None) -> str:
        """坐标直用判据：`lng,lat` 形态直返；地址文本走 maps_geo 前置（GCJ-02）。

        `city` 上下文（联调缺陷修复 2026-12-30——歧义地址跨城错位）：非空白时进
        maps_geo 的 `city` 参数（官方语义=限定地理编码搜索范围）；缺省 None=
        不带约束（既有调用形态逐字节不变）。city 约束下零结果仍走既有失败语义
        （AmapToolError 不静默）——**不回退无约束重试**（回退即静默重引错位坐标，
        与本修复目的相悖）。
        """
        compact = value.replace(" ", "")
        if _COORD_RE.match(compact):
            return compact
        geo_args: dict[str, Any] = {"address": value}
        city_name = (city or "").strip()
        if city_name:
            geo_args["city"] = city_name
        payload = await self.call_raw("maps_geo", geo_args)
        results = payload.get("results")
        first = (
            results[0]
            if isinstance(results, list) and results and isinstance(results[0], Mapping)
            else None
        )
        location = first.get("location") if isinstance(first, Mapping) else None
        if not isinstance(location, str) or not location.strip():
            raise AmapToolError(
                "地址地理编码无结果或缺 location（GCJ-02 前置失败）："
                f"{_sanitize_error_text(value, limit=60)}",
                retryable=False,
            )
        return location.strip()


def _truncate_output(key: str, value: Any) -> Any:
    """出参递归截断（fliggy._truncate_value 同族形态——体量帽单一实现位）：
    字符串值帽 `MAX_OUTPUT_FIELD_CHARS`（URL/图片键宽帽 `MAX_OUTPUT_URL_CHARS`
    豁免保真）、列表条目帽 `MAX_OUTPUT_ITEMS`（丢尾不丢头）、映射逐键下钻。"""
    if isinstance(value, str):
        if any(marker in key.lower() for marker in _OUTPUT_PRESERVE_MARKERS):
            return value[:MAX_OUTPUT_URL_CHARS]
        return value[:MAX_OUTPUT_FIELD_CHARS]
    if isinstance(value, list):
        return [_truncate_output(key, item) for item in value[:MAX_OUTPUT_ITEMS]]
    if isinstance(value, dict):
        return {sub_key: _truncate_output(sub_key, sub_value) for sub_key, sub_value in value.items()}
    return value


def _wrap_external_payload(payload: dict[str, Any]) -> str:
    """出参包裹（lens③ 铁律）：业务 JSON 串经体量帽截断 + neutralize_content 中性化 +
    `<external_content source="amap" type="web">` 包裹后返回——外部 POI 描述/
    路线/预警文本不得裸进模型上下文（评审 P1 修复轮；toolkit web_search/url_reader
    先例同族，包裹格式单一事实源=app.agent.external_content）。"""
    return external_content(
        neutralize_content(json.dumps(_truncate_output("payload", payload), ensure_ascii=False)),
        source=AMAP_SOURCE,
        kind="web",
    )


def build_amap_tools(channel: AmapChannel) -> list[Any]:
    """三用途包装工具构造（专家消费入口——批次 4 装配面）。

    暴露面=白名单子集（amap_poi/amap_route/amap_weather 三件 LangChain 工具，
    15 工具非全量透出）；出参=业务 JSON 字符串经 `<external_content>` 包裹+
    中性化（ensure_ascii=False 中文直出——外部内容进上下文包裹铁律，lens③）；
    失败=AmapToolError 上抛（**不静默空串**——降级语义由消费方专家 middleware/
    节点承担，立项 §3.5 容错分层：单源失败降链、全断「未验证」占位行）。
    """
    @tool("amap_poi")
    async def amap_poi(
        query: str,
        city: str | None = None,
        around_location: str | None = None,
        radius: int | None = None,
        detail_limit: int = _DEFAULT_POI_DETAIL_LIMIT,
    ) -> str:
        """Search places/POIs on Amap (高德地点检索，GCJ-02 坐标系).

        Two-hop: text/around search returns POI ids, then detail enriches each with
        location/rating/opening-hours/ticket-ordering. Use `around_location`
        (GCJ-02 "lng,lat") for nearby search instead of keyword text search.

        Args:
            query (str, required): POI 检索词（如「西湖」「咖啡馆」）.
            city (str, optional): 城市名（text 搜索限定，如「杭州」）.
            around_location (str, optional): 周边搜索锚点 GCJ-02 坐标 "lng,lat"（如 "116.47,39.99"）.
            radius (int, optional): 周边搜索半径米（如 1000）.
            detail_limit (int): 二跳 detail 补齐条数上限（缺省 5，帽 10）.
        """
        payload = await channel.poi(
            query,
            city=city,
            around_location=around_location,
            radius=radius,
            detail_limit=detail_limit,
        )
        return _wrap_external_payload(payload)

    @tool("amap_route")
    async def amap_route(
        origin: str,
        destination: str,
        mode: str = "driving",
        origin_city: str | None = None,
        destination_city: str | None = None,
    ) -> str:
        """Route planning on Amap (高德路径规划——driving 实装，坐标 GCJ-02).

        origin/destination 接受 GCJ-02 坐标 "lng,lat" 或地址文本（地址自动先
        geocode 转坐标再规划）。地址文本入参时**务必提供所在城市**（origin_city/
        destination_city）——缺省地理编码可能跨城错位（如「西湖风景名胜区」
        不带城市约束会解析到漳州而非杭州西湖）。mode 仅 driving 实装；
        transit/walking/bicycling 为注册扩展位（调用即明确失败）。

        Args:
            origin (str, required): 起点 GCJ-02 坐标 "lng,lat" 或地址文本.
            destination (str, required): 终点 GCJ-02 坐标或地址文本.
            mode (str): 出行方式，缺省 "driving"（仅此值实装）.
            origin_city (str, optional): 起点地址所在城市名（如「杭州」——地址歧义消解，强烈建议地址文本入参时提供）.
            destination_city (str, optional): 终点地址所在城市名（如「北京」——地址歧义消解，强烈建议地址文本入参时提供）.
        """
        payload = await channel.route(
            origin,
            destination,
            mode=mode,
            origin_city=origin_city,
            destination_city=destination_city,
        )
        return _wrap_external_payload(payload)

    @tool("amap_weather")
    async def amap_weather(city: str) -> str:
        """Weather forecast on Amap (高德天气——仅境内城市、4 天预报).

        兜底链第二位（和风→高德→web_search→Tier「未验证」）：仅境内城市、
        预报 4 天；出境/更长预报走和风主通道（qweather 件）。

        Args:
            city (str, required): 境内城市名（如「北京」「杭州」）.
        """
        payload = await channel.weather(city)
        return _wrap_external_payload(payload)

    return [amap_poi, amap_route, amap_weather]
