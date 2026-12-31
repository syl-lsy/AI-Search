"""tools/registry：MCP 源注册表 + 搜索链/读取链解析 + 熔断器（ARCH §3.1/§6.2/§6.3、nacos-config §2）。

职责三层：
- **熔断器**（进程内状态）：连续 failure_threshold 次失败 → open cooldown_s → 冷却期满
  半开（下次尝试放行）→ 成功关闭 / 失败重开；参数来自 mcp.json circuit 节（热更）；
- **搜索链解析**（轮启动一次、轮内冻结）：语言门控（zh→[tavily,bocha]、非 zh→[tavily]，
  REQ-002）∩ enabled ∩ 凭证在场 ∩ 熔断实时态 → 主位互兜底；本轮适用主位全断 → 备位链
  按链序取第一个可用者（searxng 链首 → anysearch 次级，v1.18）；备位全断 → 空链（该轮
  search 失败，节点侧抛 SearchChainUnavailable → TurnRunner 500201）。enabled=false ≡
  熔断 open ≡ 凭证缺失（*_env 指针为空）。轮内中途熔断不切换备位（下一轮 resolve 反映）。
- **读取链解析**（M2 批次 1，url_reader 组同语义复用三条件）：主位 firecrawl
  （role=url_reader）→ 备位 crawl4ai（role=url_reader_backup）按链序条件装载
  （nacos-config §2 v1.8：「Firecrawl 断→Crawl4AI 顶替→双断跳过读原文」——空链
  不等价搜索链 500201，跳过语义由调用方消费）；`ToolRegistry.read` 为 guarded
  单源读取调用（返回正文全量文本——head 窗口在 url_reader 工具面做，快照全量
  口径依赖此处不截断）。
- **guarded 源调用**（schema_guard 双向，§6.2）：入参 pydantic 校验后发调用（编程错误
  不进熔断）；出参归一失败计该源一次失败（进熔断）、异常上抛由节点记 errors——不产
  state 写入、不污染上下文。

**fast 工具面白名单**：SEARCH_SOURCE_NAMES 物理不含 firecrawl/crawl4ai（url_reader 组
属 deep/读取链——共识约束的代码级保证）；READ_SOURCE_NAMES 与搜索源集互斥。凭证只经
.env（settings 单例 / 子进程 env 指针注入），绝不进日志/断言/配置字面量（ADR-005）。
"""

import asyncio
import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlparse

from pydantic import SecretStr
from typing import Any

from langchain_mcp_adapters.client import MultiServerMCPClient
from pydantic import BaseModel, ValidationError, model_validator

from app.agent.guards import is_connection_failure
from app.core.logger import AgentLog

__all__ = [
    "SEARCH_SOURCE_NAMES",
    "BACKUP_SEARCH_CHAIN",
    "SOURCE_RETRY_DELAY_S",
    "READ_SOURCE_NAMES",
    "READ_PRIMARY_SOURCES",
    "READ_BACKUP_CHAIN",
    "READ_TOOL_NAMES",
    "CircuitBreaker",
    "ReadChain",
    "SearchChain",
    "SearchChainUnavailable",
    "SourceCallError",
    "ToolRegistry",
    "guarded_source_call",
    "resolve_read_chain",
    "resolve_search_chain",
]

#: fast 搜索源白名单（物理不含 url_reader 组——firecrawl/crawl4ai 不在集合内）
SEARCH_SOURCE_NAMES = {"tavily", "bocha", "searxng", "anysearch"}

#: 搜索备位链（v1.18 链式：链首 searxng → 次级 anysearch，按链序取第一个可用者）
BACKUP_SEARCH_CHAIN: tuple[str, ...] = ("searxng", "anysearch")

#: 读取链源白名单（M2 批次 1：url_reader 组；与搜索源集互斥——物理隔离双链）
READ_SOURCE_NAMES = frozenset({"firecrawl", "crawl4ai"})

#: 读取链主位（本轮适用主位源集=Firecrawl，nacos-config §2 v1.8 备位条件装载口径）
READ_PRIMARY_SOURCES: tuple[str, ...] = ("firecrawl",)

#: 读取备位链（Firecrawl 断 → Crawl4AI 顶替；双断 → 空链跳过读原文）
READ_BACKUP_CHAIN: tuple[str, ...] = ("crawl4ai",)

#: 读取源工具名（代码常量同 SEARCH_TOOL_NAMES 先例；firecrawl_scrape=Firecrawl 官方
#: MCP 抓页工具、crawl4ai md=自部署 markdown 抽取（S0 R12 实抓实证工具面）——
#: 工具名不进 mcp.json 键位（§2 键位不含工具名），批次 2 形态探针若实测漂移改此处）
READ_TOOL_NAMES: dict[str, str] = {
    "firecrawl": "firecrawl_scrape",
    "crawl4ai": "md",
}

#: 语言门控主位源集（REQ-002：zh 双源并行；非 zh 仅 Tavily——BoCha 不跨语言兜用）
ZH_PRIMARY_SOURCES: tuple[str, ...] = ("tavily", "bocha")
EN_PRIMARY_SOURCES: tuple[str, ...] = ("tavily",)

#: 各源搜索工具名（S1/B3 实测收敛口径，代码常量；nacos-config §2 键位不含工具名。
#: tavily=下划线形态 2026-11-10 实测；bocha=R1 双工具 snake_case；searxng=wrapper 工具名）
SEARCH_TOOL_NAMES: dict[str, str] = {
    "tavily": "tavily_search",
    "bocha": "bocha_web_search",
    "searxng": "searxng_search",
    "anysearch": "search",
}

#: travel 单工具源工具名（批次 3 护栏集成轨——fliggy wrapper 单工具面，
#: spec.travel.tool_limits 同名键；工具名不进 mcp.json 键位先例同族）
TRAVEL_TOOL_NAMES: dict[str, str] = {
    "fliggy": "fliggy_search",
}

#: 全源期望工具名表（_acquire_tool 消费：搜索 + 读取双链统一装载面 + travel 单工具源）
_EXPECTED_TOOL_NAMES: dict[str, str] = {**SEARCH_TOOL_NAMES, **READ_TOOL_NAMES, **TRAVEL_TOOL_NAMES}

#: 多工具源族白名单（travel 批次 3 registry 扩展位：一源多工具——amap 15 工具按
#: 三用途白名单子集 7 件暴露，白名单本体在 tools/travel/amap.AMAP_EXPOSED_TOOLS；
#: 装载四约束〔显式超时包络/快速失败/静默失败后处理/key-in-URL 脱敏〕在 amap
#: 装载本体，registry 惰性 import 防环）。现存单工具源零改动（G3）：族源不经
#: _EXPECTED_TOOL_NAMES 单工具映射表，也不混入 SEARCH/READ_SOURCE_NAMES 双链面。
TOOL_FAMILY_SOURCES: frozenset[str] = frozenset({"amap"})

#: travel 单工具 MCP 源白名单（批次 3 护栏集成轨——fliggy 飞猪AI：stdio 薄 wrapper
#: `tools/travel/fliggy.py`，issued 工具名 fliggy_search 与 raw MCP 工具名 1:1）。
#: amap 不在集合（多工具源族走 acquire_tool_family）；搜索/读取双链源不在集合
#: （travel_toolkit 消费面）。调用上限拦截（ToolCallLimitInterceptor）经
#: `acquire_travel_tool(tool_interceptors=...)` 在装载面挂接——MCP 直载面计数。
TRAVEL_MCP_SOURCES: frozenset[str] = frozenset({"fliggy"})

#: 凭证/连接 env 指针（searxng = wrapper 子进程三件套；fliggy = wrapper 启动指针
#: 两件套——FLYAI_API_KEY 仅增强结果零配置可用（立项 §2.2/OQ-2）不作凭证门；
#: 其余 = API key）
_SOURCE_ENV_POINTERS: dict[str, tuple[str, ...]] = {
    "tavily": ("TAVILY_API_KEY",),
    "bocha": ("BOCHA_API_KEY",),
    "searxng": ("SEARXNG_URL", "SEARXNG_MCP_COMMAND", "SEARXNG_MCP_ARGS"),
    "anysearch": ("ANYSEARCH_API_KEY",),
    "fliggy": ("FLIGGY_MCP_COMMAND", "FLIGGY_MCP_ARGS"),
}

#: stdio 源子进程额外 env 注入表（P1 修复：mcp SDK stdio spawn 用白名单环境
#: get_default_environment()+server.env——任意变量不透传，必须显式注入连接指针。
#: searxng wrapper 经进程环境读 SEARXNG_URL，不注入则备位链首必失败；
#: fliggy wrapper 侧 env 契约（fliggy.py docstring 钉死）：FLYAI_CLI_COMMAND/
#: FLYAI_CLI_ARGS/FLYAI_API_KEY 须显式声明才可达）
_SOURCE_EXTRA_CHILD_ENV: dict[str, tuple[str, ...]] = {
    "searxng": ("SEARXNG_URL",),
    "fliggy": ("FLYAI_CLI_COMMAND", "FLYAI_CLI_ARGS", "FLYAI_API_KEY"),
}


#: 桩流延时扩展点（integration 心跳/取消窗口测试用；生产链路零读取——测试流经
#: conftest 假体 search 睡眠本值模拟运行窗口）
STUB_SEARCH_DELAY_S: float = 0.0

#: 同源延迟重试间隔（B11 P1b 决策 7：代码常量——环境无关节奏值，同
#: SWEEP_INTERVAL_SECONDS 先例；不入 Nacos，调优诉求出现再上收）
SOURCE_RETRY_DELAY_S: float = 2.0

#: 重试等待函数（测试注入点：单测断言延迟值，生产恒 asyncio.sleep）
_sleep = asyncio.sleep


class SearchChainUnavailable(Exception):
    """搜索链不可用（主位+备位全断 / 全源调用失败）——TurnRunner 捕获后 500201 收轮。"""


class SourceCallError(Exception):
    """单源调用失败（出参校验失败/超时/传输异常）——计熔断一次、由节点记 errors。

    B11 P1b 结构化分类（决策 7「先改造再消费」）：`retryable` = 连接类/超时类
    （httpx transport 族 / asyncio 超时 / ConnectionError / MCP transport 断连），
    由 `ToolRegistry.search` 消费做同源延迟重试一次；`original` 保留原始异常供
    诊断（分类判据来自类型，不依赖 message 字符串）。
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


@dataclass
class CircuitBreaker:
    """单源熔断器（§6.2：连续失败≥threshold → open cooldown → 半开探测）。"""

    failure_threshold: int = 3
    cooldown_s: float = 60.0
    consecutive_failures: int = 0
    opened_at: float | None = None

    def is_open(self, now: float) -> bool:
        """open=冷却期内；冷却期满即半开（False——下次尝试放行，成败在 record_* 定夺）。"""
        if self.opened_at is None:
            return False
        return now < self.opened_at + self.cooldown_s

    def record_success(self, now: float) -> None:
        """成功：关闭并重置连续计数。"""
        self.consecutive_failures = 0
        self.opened_at = None

    def record_failure(self, now: float) -> None:
        """失败：连续计数 +1；达阈值（或半开期再败）→ open 新一轮冷却。"""
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.failure_threshold:
            self.opened_at = now


@dataclass(frozen=True)
class SearchChain:
    """轮内冻结的搜索链（轮启动解析一次；熔断翻转不改本对象——下一轮 resolve 反映）。

    sources=本轮可用源（语言门控 + 互兜底/备位装载后）；backup=备位源名（无则 None）；
    degraded=True 表示发生了互兜底/备位装载（必须出现在 stage detail 与 done.degraded，
    §6.2）；detail=stage(search, running) 的链摘要。
    """

    sources: list[str]
    backup: str | None
    degraded: bool
    detail: str


def resolve_search_chain(
    mcp_payload: Mapping[str, Any] | None,
    query_lang: str,
    registry: "ToolRegistry",
    *,
    clock: Callable[[], float] = time.monotonic,
) -> SearchChain:
    """搜索链解析（轮启动一次；纯决策函数，零网络）。"""
    now = clock()
    primaries = ZH_PRIMARY_SOURCES if query_lang == "zh" else EN_PRIMARY_SOURCES
    servers = mcp_payload.get("servers") if isinstance(mcp_payload, Mapping) else None

    def usable(name: str) -> bool:
        entry = servers.get(name) if isinstance(servers, Mapping) else None
        if not isinstance(entry, Mapping) or entry.get("enabled") is not True:
            return False  # enabled=false ≡ 缺条目 ≡ 不装载（A10 口径）
        breaker = registry.breakers.get(name)
        if breaker is not None and breaker.is_open(now):
            return False  # 熔断 open
        return registry.credential_ready(name)

    available = [name for name in primaries if usable(name)]
    if available:
        degraded = len(available) < len(primaries)
        if degraded:
            missing = [name for name in primaries if name not in available]
            detail = f"{'/'.join(available)}（降级：{'/'.join(missing)} 熔断）"
        else:
            detail = "+".join(available)
        return SearchChain(sources=available, backup=None, degraded=degraded, detail=detail)

    for name in BACKUP_SEARCH_CHAIN:  # 链序：searxng 链首 → anysearch 次级（v1.18）
        if usable(name):
            return SearchChain(
                sources=[name],
                backup=name,
                degraded=True,
                detail=(
                    f"{name}（备位装载：主位 {'/'.join(primaries)} 全部不可用；"
                    f"备位链序 {'→'.join(BACKUP_SEARCH_CHAIN)}）"
                ),
            )
    return SearchChain(sources=[], backup=None, degraded=True, detail="主位与备位链全部不可用")


@dataclass(frozen=True)
class ReadChain:
    """轮内冻结的读取链（url_reader 组，M2 批次 1；解析语义同 SearchChain）。

    sources=本轮可用读取源（主位 firecrawl → 备位 crawl4ai 条件装载后）；backup=备位
    源名（无则 None）；degraded=True 表示发生了备位装载（stage detail 标注）；detail=
    stage(read, running) 的链摘要。**空链 ≠ 搜索链的 500201**：读取链全断语义为「跳过
    读原文」（nacos-config §2 v1.8），由调用方（deep 节点）消费。
    """

    sources: list[str]
    backup: str | None
    degraded: bool
    detail: str


def resolve_read_chain(
    mcp_payload: Mapping[str, Any] | None,
    registry: "ToolRegistry",
    *,
    clock: Callable[[], float] = time.monotonic,
) -> ReadChain:
    """读取链解析（纯决策函数，零网络；三条件判定与搜索链 usable 同型）。"""
    now = clock()
    servers = mcp_payload.get("servers") if isinstance(mcp_payload, Mapping) else None

    def usable(name: str) -> bool:
        entry = servers.get(name) if isinstance(servers, Mapping) else None
        if not isinstance(entry, Mapping) or entry.get("enabled") is not True:
            return False  # enabled=false ≡ 缺条目 ≡ 不装载（A10 口径）
        breaker = registry.breakers.get(name)
        if breaker is not None and breaker.is_open(now):
            return False  # 熔断 open
        return registry.credential_ready(name)

    available = [name for name in READ_PRIMARY_SOURCES if usable(name)]
    if available:
        return ReadChain(
            sources=available, backup=None, degraded=False, detail="+".join(available)
        )
    for name in READ_BACKUP_CHAIN:  # 链序：crawl4ai（url_reader_backup，R12）
        if usable(name):
            return ReadChain(
                sources=[name],
                backup=name,
                degraded=True,
                detail=(
                    f"{name}（备位装载：主位 {'/'.join(READ_PRIMARY_SOURCES)} 不可用；"
                    f"备位链序 {'→'.join(READ_BACKUP_CHAIN)}）"
                ),
            )
    return ReadChain(
        sources=[], backup=None, degraded=True, detail="主位与备位链全部不可用（跳过读原文）"
    )


class _SearchArgs(BaseModel):
    """搜索调用入参边界（本节点构造的编程面——extra 容忍各源扩展参数）。

    查询文本跨源两种参数名：通用 `query` / searxng wrapper 扁平 `q`——二选一非空。
    """

    model_config = {"extra": "allow"}
    query: str | None = None
    q: str | None = None

    @model_validator(mode="after")
    def _query_text_present(self) -> "_SearchArgs":
        if not (self.query or "").strip() and not (self.q or "").strip():
            raise ValueError("query/q 至少一项非空（查询文本在场）")
        return self


_BOCHA_ENTRY_RE = re.compile(
    r"Title:\s*(?P<title>.*?)\nURL:\s*(?P<url>\S+)(?:\nDescription:\s*(?P<desc>.*))?",
    re.S,
)


def _parse_bocha_text(text: str) -> list[dict[str, Any]]:
    """BoCha MCP 文本形态解析（实测出参=「Title:/URL:/Description:」散文块，无 JSON 面）。"""
    out: list[dict[str, Any]] = []
    for entry in re.split(r"\n(?=Title: )", text.strip()):
        match = _BOCHA_ENTRY_RE.match(entry.strip())
        if match is None:
            continue
        out.append({
            "url": match.group("url").strip(),
            "title": match.group("title").strip(),
            "snippet": (match.group("desc") or "").strip(),
            "score": 0.0,  # 文本形态无 score 字段——落 0.0（§2.5 渲染兜底同口径）
        })
    return out


_ANYSEARCH_ENTRY_RE = re.compile(
    r"###\s*\d+\.\s*(?P<title>.*?)\n\s*-\s*\*\*URL\*\*:\s*(?P<url>\S+)"
    r"(?P<rest>.*?)(?=\n###\s*\d+\.\s|\Z)",
    re.S,
)


def _parse_anysearch_text(text: str) -> list[dict[str, Any]]:
    """AnySearch MCP 文本形态解析（实测出参=「### N. Title / - **URL**: …」markdown 块）。"""
    out: list[dict[str, Any]] = []
    for match in _ANYSEARCH_ENTRY_RE.finditer(text):
        rest_lines = [
            line.strip().lstrip("- ").strip()
            for line in match.group("rest").splitlines()
            if line.strip() and not line.strip().startswith(("-", "###"))
        ]
        out.append({
            "url": match.group("url").strip(),
            "title": match.group("title").strip(),
            "snippet": " ".join(rest_lines)[:500],
            "score": 0.0,  # 文本形态无 score 字段——落 0.0（§2.5 渲染兜底同口径）
        })
    return out


def _unwrap_mcp_content(raw: Any) -> Any:
    """MCP content block 解包（langchain-mcp-adapters 出参形态——2026-11-10 实测）：
    str 直接返回；[{"type":"text","text":...}] 单块 JSON 优先解析、多块拼文本。"""
    if isinstance(raw, list) and raw and all(
        isinstance(block, Mapping) and block.get("type") == "text" and isinstance(block.get("text"), str)
        for block in raw
    ):
        texts = [block["text"] for block in raw]
        if len(texts) == 1:
            try:
                return json.loads(texts[0])
            except json.JSONDecodeError:
                return texts[0]
        return "\n\n".join(texts)
    return raw


def _url_allowed(url: str) -> bool:
    """URL 协议白名单（评审修复 1——发现 7）：http/https 且带主机（绝对 URL）。

    与 fuse_rerank._url_allowed 同判据——在归一层统一收口（fast/deep/supplement
    三消费面一次覆盖）；白名单外条目逐条丢弃不抛（缺 url 条目 continue 同款）。
    tools 局不 import nodes（依赖方向 nodes→tools），故本地实现同判据。
    """
    parsed = urlparse(url)
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def _allowlisted(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """候选列表协议白名单过滤（发现 7——三出口 bocha/anysearch/通用统一收口）。"""
    return [item for item in candidates if _url_allowed(str(item.get("url") or ""))]


def _normalize_search_output(source: str, raw: Any) -> list[dict[str, Any]]:
    """各源 MCP 搜索出参 → candidates 归一（url 必备；content/snippet 兜底；score 数值化）。

    URL 协议白名单（评审修复 1——发现 7）：全部出口逐条过滤非常规 scheme（file/
    ftp/javascript/data 等与无 netloc 相对形态），白名单外丢弃——防非常规 URL 进
    collected_sources/sources 表/SSE 来源卡（后端契约面防线）。

    图片字段增量透传（A6，REQ-004 / api.md §7.2 v1.12；现有键零改动）：
    - SearXNG `img_src`（+ `img_width`/`img_height` 数值型）逐条附带——主通道，天然带相关性；
    - 顶层 `images` 数组（Tavily）无逐条来源页绑定 → 归一为 `query_images` 池挂载到
      首个候选（次级通道；**不伪造逐条绑定**），零候选时随空集丢弃；
    - BoCha/AnySearch 文本形态无图字段 → 自然不产图（禁止硬造）。
    出参形态异常（无结果集/条目缺 url）→ ValueError（schema_guard 计该源一次失败）。
    """
    if source == "bocha":
        text = raw if isinstance(raw, str) else None
        if text is None and isinstance(raw, list):
            blocks = [b.get("text", "") for b in raw if isinstance(b, Mapping)]
            text = "\n\n".join(str(t) for t in blocks)
        if not isinstance(text, str) or "URL:" not in text:
            raise ValueError("bocha 出参非 Title/URL/Description 文本形态")
        return _allowlisted([{**item, "origin": source} for item in _parse_bocha_text(text)])
    if source == "anysearch":
        text = raw if isinstance(raw, str) else None
        if text is None and isinstance(raw, list):
            blocks = [b.get("text", "") for b in raw if isinstance(b, Mapping)]
            text = "\n\n".join(str(t) for t in blocks)
        if not isinstance(text, str) or "**URL**" not in text:
            raise ValueError("anysearch 出参非 markdown 搜索结果文本形态")
        return _allowlisted([{**item, "origin": source} for item in _parse_anysearch_text(text)])

    items: Any = _unwrap_mcp_content(raw)
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{source} 出参非 JSON") from exc
    payload_map = items if isinstance(items, Mapping) else None
    if isinstance(items, Mapping):
        items = items.get("results") or items.get("data") or items.get("items")
    if not isinstance(items, list):
        raise ValueError(f"{source} 出参缺结果集（results/data）")
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url:
            continue
        score_raw = item.get("score")
        snippet = item.get("content") or item.get("snippet") or item.get("description") or ""
        entry: dict[str, Any] = {
            "url": url,
            "title": str(item.get("title") or url),
            "snippet": str(snippet),
            "score": float(score_raw) if isinstance(score_raw, (int, float)) else 0.0,
            "origin": source,
        }
        img_src = item.get("img_src")  # A6 主通道：逐条附带图（str 才透传，畸形丢弃）
        if isinstance(img_src, str) and img_src.strip():
            entry["img_src"] = img_src
        for dim in ("img_width", "img_height"):  # 尺寸上游可得才携带（数值型）
            value = item.get(dim)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                entry[dim] = value
        out.append(entry)
    if payload_map is not None and out:  # A6 次级通道：顶层 images 池挂载到首个候选
        pool: list[dict[str, Any]] = []
        for image in payload_map.get("images") or []:
            if isinstance(image, str) and image.strip():
                pool.append({"url": image})
            elif isinstance(image, Mapping) and isinstance(image.get("url"), str) and image["url"].strip():
                pool_entry: dict[str, Any] = {"url": image["url"]}
                description = image.get("description") or image.get("title")
                if isinstance(description, str) and description.strip():
                    pool_entry["title"] = description
                pool.append(pool_entry)
        if pool:
            out[0]["query_images"] = pool
    return _allowlisted(out)


def _search_args(source: str, query: str, time_range: str | None, top_k: int) -> dict[str, Any]:
    """各源调用参数（time_range 仅透传 Tavily——ARCH §4.1；其余源不接收该参数）。

    Tavily 附带 `include_images: true`（A6 次级通道数据前提——顶层 images 数组，
    无逐条排序作池透传）；其余源无该参数面。
    """
    if source == "tavily":
        args: dict[str, Any] = {"query": query, "max_results": top_k, "include_images": True}
        if time_range:
            args["time_range"] = time_range
        return args
    if source == "bocha":
        return {"query": query, "count": top_k, "summary": True}
    if source == "searxng":
        # wrapper 扁平签名 `q`（SearxngSearchInput extra="forbid"，工具名 searxng_search；
        # B3 冒烟证伪嵌套 params 形态后钉死）。top_k 不透传——SearXNG JSON API 无对应参数
        return {"q": query}
    return {"query": query}  # anysearch：最小面


class _ReadArgs(BaseModel):
    """读取调用入参边界（url_reader 组——本节点构造的编程面）。"""

    url: str

    @model_validator(mode="after")
    def _url_present(self) -> "_ReadArgs":
        if not self.url.strip():
            raise ValueError("url 必填（非空白）")
        return self


def _read_args(source: str, url: str) -> dict[str, Any]:
    """读取源调用参数（offset/limit 是工具面本地窗口，不透传上游）。

    firecrawl 附带 `formats: ["markdown"]`（抓取正文形态契约——快照/窗口共用该形态）；
    crawl4ai `md` 工具最小面 {"url": …}（S0 R12 实抓形态）。
    """
    if source == "firecrawl":
        return {"url": url, "formats": ["markdown"]}
    return {"url": url}  # crawl4ai：最小面


def _normalize_read_output(source: str, raw: Any) -> str:
    """读取源 MCP 出参 → 正文全量文本（head 窗口在 url_reader 工具面做，此处不截断）。

    兼容形态：str 直返；MCP content 块解包（_unwrap_mcp_content）；顶层映射优先取
    markdown → content → text → description 首个非空 str。无正文 → ValueError
    （schema_guard 计该源一次失败）。
    """
    data = _unwrap_mcp_content(raw)
    text: str | None = None
    if isinstance(data, str):
        text = data
    elif isinstance(data, Mapping):
        for key in ("markdown", "content", "text", "description"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                text = value
                break
    if text is None or not text.strip():
        raise ValueError(f"{source} 出参缺正文（markdown/content/text 均无）")
    return text


def guarded_source_call(
    *,
    invoke: Callable[[dict[str, Any]], Any],
    args_model: type[BaseModel],
    args: dict[str, Any],
    normalize: Callable[[Any], Any],
    breaker: CircuitBreaker,
    timeout_s: float,
    clock: Callable[[], float] = time.monotonic,
    record_circuit: bool = True,
) -> Any:
    """schema_guard 双向校验的单源**物理**调用（返回协程）。

    入参校验失败=编程错误 → ValueError（熔断计数不动、不发调用）；出参归一失败/调用
    异常/超时 → SourceCallError（携带 `retryable` 连接类分类与原始异常）。
    normalize 返回形态由调用面定（搜索=候选列表；读取=正文 str，M2 批次 1）。

    `record_circuit=False`（B11 P1b 逻辑调用计账）：本函数不改熔断状态——由调用方
    （`ToolRegistry.search`）在一次**逻辑调用**（首试+同源重试）收口时统一记一次
    success/failure，防两次物理失败打穿 `failure_threshold=3`（决策 7）。
    """
    async def _run() -> Any:
        try:
            args_model.model_validate(args)
        except ValidationError as exc:
            raise ValueError(f"入参校验失败（编程错误）：{exc}") from exc
        try:
            async with asyncio.timeout(timeout_s):
                raw = await invoke(args)
            candidates = normalize(raw)
        except Exception as exc:
            if record_circuit:
                breaker.record_failure(clock())
            raise SourceCallError(
                f"{type(exc).__name__}: {exc}",
                retryable=is_connection_failure(exc),
                original=exc,
            ) from exc
        if record_circuit:
            breaker.record_success(clock())
        return candidates

    return _run()


class ToolRegistry:
    """进程级工具注册表：熔断状态 + 源连接缓存 + guarded 搜索调用。

    生产由 lifespan start_tools_registry() 启动（进程级持有者，与 event_bus/asset_center
    同型）；TurnRunner 轮启动 bind(mcp 快照) + resolve(chain) 一次、轮内冻结；stdio
    子进程与连接按 (server, entry 指纹) 进程内复用（nacos-config §2 装载时机条）。
    """

    def __init__(self) -> None:
        self.breakers: dict[str, CircuitBreaker] = {}
        self._entries: dict[str, Mapping[str, Any]] = {}
        self._clients: dict[str, Any] = {}
        self._tools: dict[str, Any] = {}
        self._families: dict[str, dict[str, Any]] = {}  # travel 批次 3：多工具源族缓存
        # 双评 P1：travel 单工具源首装 interceptor 存储（缓存命中面 budget 重绑——
        # aclose 同族清零）
        self._travel_interceptors: dict[str, list[Any]] = {}

    # ---- 凭证在场性（源可用性三条件之一；测试假体覆写本方法）----

    def credential_ready(self, server: str) -> bool:
        """*_env 指针指向的凭证/连接值在场（空值=缺失=该源不可用）。值绝不外泄。

        有意设计（装载门窄于解析面，安全方向）：searxng 等连接指针类走
        _resolve_pointer 双渠道（settings 空值回落 os.environ）；tavily/bocha/
        anysearch/firecrawl/crawl4ai 等 API-key 密钥类只信 settings 单例——密钥
        语义不进进程环境。
        """
        from app.core.config import mcp_settings

        if server == "tavily":
            return bool(mcp_settings.tavily_api_key.get_secret_value())
        if server == "bocha":
            return bool(mcp_settings.bocha_api_key.get_secret_value())
        if server == "anysearch":
            return bool(mcp_settings.anysearch_api_key.get_secret_value())
        if server == "firecrawl":
            # 读取链主位（M2 批次 1 修复：原实现直接 return False——凭证真实检查）
            return bool(mcp_settings.firecrawl_api_key.get_secret_value())
        if server == "crawl4ai":
            # 读取链备位（M2 批次 1 修复同上；url 指针有内置默认，凭证=token 在场性）
            return bool(mcp_settings.crawl4ai_api_token.get_secret_value())
        if server == "searxng":
            # wrapper 三件套走统一指针渠道（settings 单例优先 → 空值/未声明回落进程
            # 环境）：.env + make dev 形态值在 settings 单例（B3 R12 注遗留②修复——
            # 原实现只查 os.environ，该形态下恒 False、备位链首不可装载）
            return all(
                bool(self._resolve_pointer(name).strip())
                for name in _SOURCE_ENV_POINTERS[server]
            )
        if server == "amap":
            # travel 批次 3（nacos-config §2 amap 条目）：URL 指针类走双渠道；key
            # （auth=AMAP_WEB_KEY）为密钥类**只信 settings 单例**——tavily/bocha
            # 同门（密钥语义不进进程环境；装载门窄于解析面=有意安全方向）
            url_env = str((self._entries.get(server) or {}).get("url_env") or "AMAP_MCP_URL")
            return bool(self._resolve_pointer(url_env).strip()) and bool(
                mcp_settings.amap_web_key.get_secret_value().strip()
            )
        if server == "fliggy":
            # travel 批次 3 护栏集成轨（nacos-config §2 fliggy 条目）：wrapper 启动
            # 指针双渠道（searxng 同门）；FLYAI_API_KEY 仅增强结果零配置可用
            # （立项 §2.2/OQ-2）——不作凭证门
            return all(
                bool(self._resolve_pointer(name).strip())
                for name in _SOURCE_ENV_POINTERS[server]
            )
        return False

    # ---- 轮启动绑定与链解析 ----

    def bind(self, mcp_payload: Mapping[str, Any]) -> None:
        """绑定本轮 mcp 快照（连接条目 + 熔断参数热更面）；连接对象按指纹惰性重建。"""
        servers = mcp_payload.get("servers") if isinstance(mcp_payload, Mapping) else None
        self._entries = {
            name: entry
            for name, entry in (servers or {}).items()
            if isinstance(entry, Mapping)
        }
        for name, entry in self._entries.items():
            circuit = entry.get("circuit") or {}
            breaker = self.breakers.setdefault(
                name, CircuitBreaker(failure_threshold=3, cooldown_s=60.0)
            )
            try:  # 热更熔断参数（状态保留——进程内连续计数不因配置换版清零）
                breaker.failure_threshold = max(1, int(circuit.get("failure_threshold", 3)))
                breaker.cooldown_s = max(1.0, float(circuit.get("cooldown_s", 60)))
            except (TypeError, ValueError):
                pass

    def resolve(self, mcp_payload: Mapping[str, Any] | None, query_lang: str) -> SearchChain:
        """搜索链解析（轮启动一次；见 resolve_search_chain）。"""
        return resolve_search_chain(mcp_payload, query_lang, self)

    def resolve_read(self, mcp_payload: Mapping[str, Any] | None) -> ReadChain:
        """读取链解析（轮启动一次；见 resolve_read_chain——M2 deep 消费面）。"""
        return resolve_read_chain(mcp_payload, self)

    # ---- guarded 搜索调用（web_search 节点消费面）----

    async def search(
        self,
        query: str,
        source: str,
        *,
        time_range: str | None = None,
        top_k: int = 5,
        retry_sink: dict[str, int] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> list[dict[str, Any]]:
        """单源 guarded 搜索（逻辑调用）：mcp timeout 包络 + schema_guard + 同源延迟重试。

        B11 P1b（决策 7）：
        - **同源延迟重试一次**：首试失败且为连接类/超时类（`SourceCallError.retryable`）
          → 等待 `SOURCE_RETRY_DELAY_S`（2s 代码常量）后重试一次；重试仍失败才进入
          既有换源/短路语义（4xx 凭证类、出参归一失败、入参编程错误零重试）。
        - **熔断按逻辑调用计账**：首试+重试只记一次 success/failure——重试成功计
          success（连续计数清零）、重试再失败计一次 failure（防 2 次物理失败立即
          打穿 failure_threshold=3）。
        - `retry_sink`：源名→重试次数累加（web_search 汇入 `stage(search,done).extra
          .source_retries` 留痕，api.md §7.2 v1.19；无重试时零键）。
        """
        if source not in SEARCH_SOURCE_NAMES:
            raise SearchChainUnavailable(f"{source} 不在 fast 搜索源白名单")
        entry = self._entries.get(source) or {}
        timeout_s = float(entry.get("timeout_s", 10))
        breaker = self.breakers.setdefault(
            source, CircuitBreaker(failure_threshold=3, cooldown_s=60.0)
        )
        tool = await self._acquire_tool(source)
        args = _search_args(source, query, time_range, top_k)

        async def _invoke(call_args: dict[str, Any]) -> Any:
            return await tool.ainvoke(call_args)

        retried = False
        while True:
            try:
                candidates = await guarded_source_call(
                    invoke=_invoke,
                    args_model=_SearchArgs,
                    args=args,
                    normalize=lambda raw: _normalize_search_output(source, raw),
                    breaker=breaker,
                    timeout_s=timeout_s,
                    record_circuit=False,  # 逻辑调用计账：熔断在本方法收口处统一记
                )
            except SourceCallError as exc:
                if exc.retryable and not retried:
                    retried = True
                    if retry_sink is not None:
                        retry_sink[source] = retry_sink.get(source, 0) + 1
                    AgentLog(
                        message=(
                            f"搜索源连接类失败——{SOURCE_RETRY_DELAY_S:g}s 后同源重试一次："
                            f"source={source} error={type(exc.original).__name__ if exc.original else 'SourceCallError'}"
                        ),
                        graph="web_search",
                    ).warning()
                    await _sleep(SOURCE_RETRY_DELAY_S)
                    continue
                breaker.record_failure(clock())
                if retried:
                    AgentLog(
                        message=f"搜索源同源重试仍失败：source={source}",
                        graph="web_search",
                    ).warning()
                raise
            breaker.record_success(clock())
            if retried:
                AgentLog(
                    message=f"搜索源同源重试成功：source={source}", graph="web_search"
                ).info()
            return candidates

    async def read(
        self,
        url: str,
        source: str,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> str:
        """单源 guarded 读取（url_reader 组，M2 批次 1）：timeout 包络 + schema_guard。

        返回**正文全量文本**（head 窗口在 url_reader.firecrawl_read 工具面做——快照
        「对象全量存 MinIO」口径依赖此处不截断）。失败计该源一次熔断（无同源重试——
        读取失败语义为节点侧换源/跳过，nacos §2 v1.8）。
        """
        if source not in READ_SOURCE_NAMES:
            raise SearchChainUnavailable(
                f"{source} 不在读取链源白名单（{sorted(READ_SOURCE_NAMES)}）"
            )
        entry = self._entries.get(source) or {}
        timeout_s = float(entry.get("timeout_s", 30))
        breaker = self.breakers.setdefault(
            source, CircuitBreaker(failure_threshold=3, cooldown_s=60.0)
        )
        tool = await self._acquire_tool(source)
        args = _read_args(source, url)

        async def _invoke(call_args: dict[str, Any]) -> Any:
            return await tool.ainvoke(call_args)

        return await guarded_source_call(
            invoke=_invoke,
            args_model=_ReadArgs,
            args=args,
            normalize=lambda raw: _normalize_read_output(source, raw),
            breaker=breaker,
            timeout_s=timeout_s,
            clock=clock,
        )

    # ---- 多工具源族装载（travel 批次 3 扩展位——一源多工具）----

    async def acquire_tool_family(self, source: str) -> dict[str, Any]:
        """多工具源族装载（amap=三用途白名单子集 7 工具，travel 批次 3）。

        缓存/指纹/凭证门与 `_acquire_tool` 同型（扩展现有类与装载路径不另起炉灶）：
        条目指纹（json 全量）惰性重建、`_families` 按 source 缓存工具族 dict。装载
        本体委托 `tools/travel/amap.load_amap_family`（包装层四约束在彼处——显式
        超时包络〔条目 timeout_s 键消费，缺失回落 DEFAULT_AMAP_TIMEOUT_S=30≡契约
        §2 钉值〕/快速失败/白名单校验/key-in-URL 脱敏；registry 惰性 import 防环）。
        白名单外源 → SearchChainUnavailable（单工具路径不受扰——G3）。
        """
        if source not in TOOL_FAMILY_SOURCES:
            raise SearchChainUnavailable(
                f"{source} 不在多工具源族白名单（{sorted(TOOL_FAMILY_SOURCES)}）"
            )
        if source not in self._entries:
            # 条目绑定门前置（对齐 acquire_travel_tool 同款防御面）：mcp.json 快照
            # 缺该 server 时 credential_ready 可能凭 .env 指针为真，不得越过快照门。
            raise SearchChainUnavailable(
                f"{source} 条目未绑定（mcp.json 快照缺失该 server——bind 后再装载）"
            )
        fingerprint = self._entry_fingerprint(source)
        cached = self._families.get(source)
        if cached is not None and self._clients.get(source, (None,))[0] == fingerprint:
            return cached
        if not self.credential_ready(source):
            raise SearchChainUnavailable(
                f"{source} 凭证/连接指针缺失（url_env/auth——credential_ready false）"
            )
        entry = self._entries.get(source) or {}
        from app.agent.tools.travel.amap import (  # 局部导入：registry 不拖 travel 包
            DEFAULT_AMAP_TIMEOUT_S,
            load_amap_family,
        )

        try:
            timeout_s = float(entry.get("timeout_s", DEFAULT_AMAP_TIMEOUT_S))
        except (TypeError, ValueError):
            timeout_s = DEFAULT_AMAP_TIMEOUT_S  # 非法值回落缺省（对齐 toolkit _entry_timeout）
        client, family = await load_amap_family(
            entry, resolve_pointer=self._resolve_pointer, timeout_s=timeout_s
        )
        self._clients[source] = (fingerprint, client)
        self._families[source] = family
        return family

    # ---- travel 单工具源装载（批次 3 护栏集成轨——fliggy）----

    async def acquire_travel_tool(
        self, source: str, *, tool_interceptors: list[Any] | None = None
    ) -> Any:
        """travel 单工具 MCP 源装载（fliggy_search——issued 名与 raw 名 1:1）。

        - 白名单门：source ∈ TRAVEL_MCP_SOURCES（搜索/读取双链源与族源 amap 不经
          本扩展位——各自既有路径不受扰）；
        - 凭证门：credential_ready（wrapper 启动指针两件套）——缺失即拒绝（快速
          上报，装载面窄于发放面=有意安全方向，amap family 同型）；
        - `tool_interceptors` 透传 MultiServerMCPClient 构造（MCP 直载面调用上限
          拦截——guards.ToolCallLimitInterceptor 消费）；缺省 None=存量单工具路径
          构造形态逐字节不变（G3）；
        - 缓存/指纹与 `_acquire_tool` 同型（条目指纹惰性重建）。
        """
        if source not in TRAVEL_MCP_SOURCES:
            raise SearchChainUnavailable(
                f"{source} 不在 travel 单工具源白名单（{sorted(TRAVEL_MCP_SOURCES)}）"
            )
        if source not in self._entries:
            raise SearchChainUnavailable(
                f"{source} 条目未绑定（mcp.json 快照缺失该 server——bind 后再装载）"
            )
        if not self.credential_ready(source):
            raise SearchChainUnavailable(
                f"{source} 连接指针缺失（command_env/args_env——credential_ready false）"
            )
        # 双评 P1 修复（缓存命中面 interceptor budget 重绑）：连接/工具对象按条目指纹
        # 进程级缓存（nacos §2「(server, 指纹) 复用」），缓存命中时发放工厂携带的新
        # budget interceptor 会被丢弃——首装实例必须逐发放重绑到当前 budget，否则旧
        # budget 跨轮跨专家累积达上限后对所有后续消费者永久短路、新 budget 恒 0 计数
        # （nacos §3 tool_limits「每工具每专家轮内计数」契约语义失效）。rebind 走
        # duck-typed 方法探测（registry 不 import travel 面）。
        stored = self._travel_interceptors.get(source)
        if stored and tool_interceptors:
            for kept, fresh in zip(stored, tool_interceptors):
                rebind = getattr(kept, "rebind_from", None)
                if callable(rebind):
                    rebind(fresh)
        return await self._acquire_tool(source, tool_interceptors=tool_interceptors)

    @staticmethod
    def _resolve_pointer(name: str) -> str:
        """*_env 指针解析：settings 字段（大小写不敏感同名）非空优先，空值/未声明回落进程环境。

        .env 值经 pydantic-settings 进 settings 单例（不在 os.environ）——标准
        「.env + make dev」形态走单例渠道；部署/compose 注入或测试 setenv 晚于单例
        实例化时，字段空值穿透回落进程环境（两渠道统一收口）。值绝不外泄。
        """
        from app.core.config import mcp_settings

        field_name = name.lower()
        if hasattr(mcp_settings, field_name):
            value = getattr(mcp_settings, field_name)
            resolved = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
            if resolved.strip():
                return resolved
        return os.environ.get(name, "")

    async def aclose(self) -> None:
        """生命周期收口（lifespan finally）：弃持连接，stdio 子进程随会话退出回收。"""
        self._clients.clear()
        self._tools.clear()
        self._families.clear()
        self._travel_interceptors.clear()

    # ---- MCP 连接（langchain-mcp-adapters；按指纹惰性建立）----

    def _entry_fingerprint(self, source: str) -> str:
        entry = self._entries.get(source) or {}
        return json.dumps(entry, sort_keys=True, ensure_ascii=False)

    async def _acquire_tool(
        self, source: str, *, tool_interceptors: list[Any] | None = None
    ) -> Any:
        fingerprint = self._entry_fingerprint(source)
        cached = self._tools.get(source)
        if cached is not None and self._clients.get(source, (None,))[0] == fingerprint:
            return cached
        entry = self._entries.get(source) or {}
        transport = entry.get("transport")
        if transport == "stdio":
            command = self._resolve_pointer(str(entry.get("command_env", ""))).strip()
            args_text = self._resolve_pointer(str(entry.get("args_env", ""))).strip()
            if not command or not args_text:
                raise SearchChainUnavailable(f"{source} 连接指针缺失（{entry.get('command_env')}）")
            connection: dict[str, Any] = {
                "transport": "stdio",
                "command": command,
                "args": args_text.split(),
                "env": {},
            }
            auth = entry.get("auth")
            if auth:  # 凭证经子进程 env 注入（.env 值不进日志/配置字面量）
                connection["env"][str(auth)] = self._resolve_pointer(str(auth))
            # 附加连接指针注入（P1 修复）：SDK 白名单环境不透传任意变量——
            # 每源显式声明子进程需要的 env 键（searxng=SEARXNG_URL）
            for env_name in _SOURCE_EXTRA_CHILD_ENV.get(source, ()):
                value = self._resolve_pointer(env_name)
                if value:
                    connection["env"].setdefault(env_name, value)
        else:
            url_env = str(entry.get("url_env", ""))
            url = self._resolve_pointer(url_env).strip()
            if not url:
                raise SearchChainUnavailable(f"{source} 连接指针缺失（{url_env}）")
            connection = {
                "transport": "streamable_http" if transport == "http" else "sse",
                "url": url,
            }
            auth = entry.get("auth")
            if auth:
                secret = self._resolve_pointer(str(auth))
                if secret:
                    connection["headers"] = {"Authorization": f"Bearer {secret}"}
        # Connection 为 adapters 的 TypedDict 形态（运行期即 dict）——构造边界按库契约放行
        # tool_interceptors=None（缺省）=构造形态与既有路径逐字节一致（G3—— KwArg
        # 不出现在构造调用面）；travel 面（fliggy）经非 None 值挂
        # guards.ToolCallLimitInterceptor（MCP 直载面调用上限）
        if tool_interceptors is None:
            client = MultiServerMCPClient({source: connection})  # type: ignore[arg-type]
        else:
            client = MultiServerMCPClient(
                {source: connection},  # type: ignore[arg-type]
                tool_interceptors=tool_interceptors,
            )
        tools = await client.get_tools()
        by_name = {tool.name: tool for tool in tools}
        tool_name = _EXPECTED_TOOL_NAMES[source]
        if tool_name not in by_name:
            raise SearchChainUnavailable(
                f"{source} 未暴露搜索工具 {tool_name}（实测清单：{sorted(by_name)}）"
            )
        self._clients[source] = (fingerprint, client)
        self._tools[source] = by_name[tool_name]
        # 仅在新列表非空时覆盖存储（残余 #3 窄缝修复）：某次重装载不带 interceptor
        # （None）时不得把首装实例置空——否则后续带 interceptor 的缓存命中无法 rebind。
        if tool_interceptors:
            self._travel_interceptors[source] = list(tool_interceptors)
        return self._tools[source]


# ---- 进程级持有者（lifespan 启动注册；TurnRunner 经 get 取）----

_tools_registry: ToolRegistry | None = None


def start_tools_registry() -> ToolRegistry:
    """启动进程级 registry 并注册持有者（main.py lifespan 调用）；幂等返回既有实例。"""
    global _tools_registry
    if _tools_registry is None:
        _tools_registry = ToolRegistry()
    return _tools_registry


def get_tools_registry() -> ToolRegistry:
    """取进程级 registry（未启动 fail-fast——组装层尚未 start 即消费属编程错误）。"""
    if _tools_registry is None:
        raise RuntimeError(
            "ToolRegistry 尚未启动：请在 lifespan 启动钩子调用 start_tools_registry()"
        )
    return _tools_registry


def reset_tools_registry() -> None:
    """复位持有者（测试/ lifespan 逆序收口用）。"""
    global _tools_registry
    _tools_registry = None
