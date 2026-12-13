"""fuse_rerank 节点（B3 节点 4/5——ARCH §4.1 fuse_rerank 行 / §4.3 TTFT / §6.2 S0 落档通道）。

核心公式（§4.1）：`fused = kb 命中 ? rerank(candidates)[:topN] : candidates[:topN]`。
- **无 KB 标记（B3 常态，kb_search 未接入）→ 零 rerank 调用**直通截断——rerank 仅 KB
  命中时执行（保护 30s 轮预算；rerank 目标 ≤2s 不变）；
- **KB 命中** → rerank（LiteLLM 网关 /rerank 透传 qwen3-rerank——S0 落档：cohere 兼容
  通道直连百炼 compatible-api/v1/reranks）→ relevance 降序取 topN；
- **rerank 失败/超时** → 按 origin 得分降序排序兜底（不终止）+ **不置 degraded**
  （§6.2 v1.41 二分口径：机制兜底不属 api.md §7.2 degraded_reason 枚举
  timeout/budget/source_failure 任一语义，置位会被 TurnRunner._finish_completed
  一律派生为 source_failure 误标正常轮——update 语义对齐 fast_rewrite
  ._fallback_update 先例）+ errors[]/stage(search, done) extra 留痕 + AgentLog
  WARN 埋点（fuse_rerank 无独立 stage_key——api.md §7.2 枚举约束，不新增枚举值）。

参数面（轮内 spec 快照，OQ-11 同源）：topN = fast.fuse_top_n（缺省 10）；rerank 超时 =
kb.rerank_timeout_s（缺省 2s）；模型别名 = 轮内映射快照 model.mapping.rerank（缺省回落
内置默认）。snippet 截断 ≤500 chars（§4.3 TTFT 手段，M1 冻结现值）。

**REQ-071 KB 供给硬底线（plan §3.2，v1.53）**：rerank 成功后**先 `[:top_n]` 截断、
后过滤**；生效三条件=enabled=true ∧ min_rerank_score>0 ∧ rerank 实际跑成功（未跑/
失败/超时/单条无分→不过滤——「检索失败不是零命中」）；仅 KB 卡受控（web 卡零触碰）；
`action=drop` 剔除（不进 fused/不进 sources）、`action=flag` 不剔除 + errors[]
`kb_low_relevance`（`{code, stage:"search", count}`，count=低分 KB 卡数，不置
degraded；**无 extra.supply_floor 键**）；kb_only 全 drop 沿既有
`kb_only_fallback_web` 留痕与纠错回边。rerank 分经内部键 `rerank_score` 挂载
（不改变排序）供底线判断，并单独经内部信号 `emit_rerank_scores` 交 TurnRunner 落库
（sources 事件 payload 零字段变更）。

sources 事件发射点 = 本节点（最终集经 topN 截断/rerank 重排定序后 ref_no 首现冻结——
§7.2「ref_no 首次出现即冻结」；merge_dedupe 产出的去重集是本节点输入）。
**images 事件发射点 = 本节点尾部（A6，REQ-004）**：选图沿 fused 序取前 ≤IMAGES_MAX_COUNT
（ARCH:413「按相关度取 3（OQ-6）」——3 为语义化代码常量，不进 Nacos），协议白名单
http/https + URL 去重 + 池殿后补位，过滤后为空则不发射（轮内零 images 事件合法）；
**B15 图片收口**：发射前逐条 url_guard 全判据（url + source_url——字面私网/元数据/
短主机名等 SSRF 判据），拒收剔除 + errors url_rejected 留痕、不置 degraded；
发射紧邻 emit_sources 之后——§7.4 快速序列 images(可选) 位于 sources 与
stage(write,running) 之间。节点纯函数：rerank 客户端可 mock，零 DB/EventBus。
"""

import asyncio
import json
import math
import re
import uuid
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

import httpx
from langchain_core.runnables import RunnableConfig

from app.agent.graphs.signals import (
    emit_images,
    emit_rerank_scores,
    emit_sources,
    emit_stage,
)
from app.agent.guards import ensure_not_canceled
from app.agent.nodes.kb_route import kb_supply_verdict, resolve_kb_route
from app.agent.nodes.merge_dedupe import _is_kb_candidate, image_descriptor_from_candidate
from app.agent.safety.config import load_content_guard_config
from app.agent.safety.content_guard import filter_image_items
from app.agent.state import Candidate
from app.config_center.defaults import MODEL_MAPPING_CONFIG
from app.core.config import litellm_settings
from app.core.logger import AgentLog

__all__ = [
    "IMAGES_MAX_COUNT",
    "SNIPPET_MAX_CHARS",
    "cap_rerank_candidates",
    "fuse_rerank",
    "has_kb_hit",
    "rerank_document_for",
    "rerank_input_params",
    "rerank_via_gateway",
    "select_images",
    "truncate_snippets",
]

#: snippet 截断上限（§4.3：fused 每条 snippet ≤500 chars——首 token ≤2s 预算手段）
SNIPPET_MAX_CHARS = 500

#: rerank 请求兜底超时（spec kb.rerank_timeout_s 缺失时的回落值，§3 初值 2s）
_DEFAULT_RERANK_TIMEOUT_S = 2.0

#: fuse_top_n 缺省（spec fast.fuse_top_n 缺失时回落，§3 初值 10）
_DEFAULT_FUSE_TOP_N = 10

#: rerank 输入基数上界缺省（plan §4.3 / ARCH §4.1——kb.max_rerank_candidates 缺省 30；
#: 行为增量契约钉定 R27：合并超限按 origin/RRF 得分截取，被截者不进 rerank 不丢来源池）
_DEFAULT_MAX_RERANK_CANDIDATES = 30

#: rerank 输入形态缺省（§3 v1.68 REQ-074——kb.rerank_input 缺省 title=现状逐字节；
#: 枚举 title|title_content，validator 拒收之外的运行面第二道防线：枚举外回落 title）
_DEFAULT_RERANK_INPUT = "title"

#: rerank 正文截断长度缺省（§3 v1.68——kb.rerank_content_max_chars 缺省 400，
#: 800 字符 chunk 的半窗；仅 title_content 态消费、值域 100~4000 越界回落缺省）
_DEFAULT_RERANK_CONTENT_MAX_CHARS = 400
_RERANK_CONTENT_MAX_CHARS_RANGE = (100, 4000)

#: images 事件条目上限（api.md §7.2「≤3 张（OQ-6）」；ARCH:413「按相关度取 3」——
#: 语义化代码常量，口径已裁决不进 Nacos）
IMAGES_MAX_COUNT = 3

#: images 条目白名单键集（url 恒在；其余键上游缺或类型不合规则省略——api.md §7.2
#: v1.12：source_url 限 str、title 限非空 str、width/height 限 int/float 且非 bool，
#: 不置 null 不伪造；类型门口径与 merge_dedupe.image_descriptor_from_candidate 对齐）
_IMAGE_ITEM_KEYS = ("source_url", "title", "width", "height")


def has_kb_hit(candidates: Any) -> bool:
    """KB 标记判定：任一候选 origin（列表）含 "kb" 即命中。"""
    for item in candidates if isinstance(candidates, list) else []:
        if not isinstance(item, Mapping):
            continue
        origin = item.get("origin")
        if isinstance(origin, list) and "kb" in origin:
            return True
        if origin == "kb":
            return True
    return False


def rerank_input_params(kb_section: Any) -> tuple[str, int]:
    """§3 v1.68 rerank 输入形态两键安全读取（REQ-074 W1；validator 拒收之外的
    运行面第二道防线——畸形回落缺省=现状逐字节）。

    返回 (mode, max_chars)：mode ∈ {title, title_content}（枚举外回落 title）；
    max_chars 整数 100~4000（越界/非整数回落 400——仅 title_content 态消费）。
    """
    section = kb_section if isinstance(kb_section, Mapping) else {}
    raw_mode = section.get("rerank_input")
    mode = raw_mode if raw_mode in ("title", "title_content") else _DEFAULT_RERANK_INPUT
    raw_chars = section.get("rerank_content_max_chars")
    low, high = _RERANK_CONTENT_MAX_CHARS_RANGE
    if isinstance(raw_chars, bool) or not isinstance(raw_chars, int):
        max_chars = _DEFAULT_RERANK_CONTENT_MAX_CHARS
    elif low <= raw_chars <= high:
        max_chars = raw_chars
    else:
        max_chars = _DEFAULT_RERANK_CONTENT_MAX_CHARS
    return mode, max_chars


def rerank_document_for(item: Mapping[str, Any], *, mode: str, max_chars: int) -> str:
    """候选 → rerank document 文本（W1 两消费点共用单一事实源——调研 §5.3②「门与
    供给同批切换，防两套 rerank 分口径」）。

    - title 态（缺省）：`title or url` 逐字节现状（全通道适用）；
    - title_content 态：**仅 KB 卡**改「标题链 + 正文前 N 字符」（标题链=heading_path
      join " > "，正文截断 max_chars；标题链或正文缺失侧自然省略、双缺回落 title/url
      ——不伪造）；web 卡维持 title（RQ-074-OQ-03：web 卡正文参与 rerank 的时延面
      与收益面未评估，扩大留观察线）。
    """
    base = str(item.get("title") or item.get("url") or "")
    if mode != "title_content" or not _is_kb_candidate(item):
        return base
    heading = item.get("heading_path")
    chain = (
        " > ".join(str(seg) for seg in heading)
        if isinstance(heading, (list, tuple)) and heading
        else ""
    )
    content = str(item.get("content") or "")
    body = content[: max(0, int(max_chars))]
    if chain and body:
        return f"{chain}\n{body}"
    return chain or body or base


def truncate_snippets(candidates: list[Candidate]) -> list[Candidate]:
    """snippet 截断 ≤SNIPPET_MAX_CHARS（§4.3；拷贝重写不改入参）。"""
    return [
        {**item, "snippet": str(item.get("snippet") or "")[:SNIPPET_MAX_CHARS]}
        for item in candidates
    ]


def _sort_by_score(candidates: list[Candidate]) -> list[Candidate]:
    """按 origin 得分降序（rerank 失败兜底序；稳定排序保同分首见序）。"""
    return sorted(candidates, key=lambda item: float(item.get("score") or 0.0), reverse=True)


#: rerank 分合法值域（relevance 分类分 [0,1] 闭区间——P1-1 修复轮：NaN/±inf/越界
#: 分经挂载 → 内部信号 → `_decimal_or_none` → `sources.rerank_score numeric(6,4)`
#: 落库；越界触发 numeric overflow 且与事件发布同事务=整轮失败，NaN 污染标定数据）
_RERANK_SCORE_MIN = 0.0
_RERANK_SCORE_MAX = 1.0


def _rerank_score_issue(value: Any) -> str | None:
    """rerank 分值合法性分类（P1-1；None=合法可落 float）。

    类别串仅用于 warning（**零 payload 原文**——不记具体分值）：`non_numeric`
    （字符串/None/布尔等形态漂移）、`nan`、`inf`/`-inf`、`out_of_range`（[0,1]
    之外）。合法域=有限浮点且 0.0 ≤ x ≤ 1.0。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "non_numeric"
    score = float(value)
    if math.isnan(score):
        return "nan"
    if math.isinf(score):
        return "inf" if score > 0 else "-inf"
    if score < _RERANK_SCORE_MIN or score > _RERANK_SCORE_MAX:
        return "out_of_range"
    return None


async def rerank_via_gateway(
    query: str,
    documents: list[str],
    *,
    model_alias: str,
    timeout_s: float,
) -> list[float | None]:
    """LiteLLM 网关 /rerank 透传（Cohere 兼容形态）→ 按 docs index 对位的 relevance 分。

    非 2xx / 响应形态异常（含 index 越界）→ RuntimeError（节点兜底路径触发面）——
    但**单条分值非法不是形态异常**：NaN/±inf/越界/非数值按「无分」置 None + AgentLog
    warning（无分不过滤、落库 null，与既有「rerank 未跑/失败=None」语义一致——
    P1-1 修复轮：越界分直落 numeric(6,4) 会 overflow 且与事件发布同事务=整轮失败）。
    凭证经网关组 settings 单例读取，值不进日志/断言。
    """
    async with asyncio.timeout(timeout_s):
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            response = await client.post(
                str(litellm_settings.base_url).rstrip("/") + "/rerank",
                headers={
                    "Authorization": "Bearer "
                    + litellm_settings.api_key.get_secret_value()
                },
                json={"model": model_alias, "query": query, "documents": documents},
            )
    if response.status_code // 100 != 2:
        raise RuntimeError(f"rerank 网关返回 {response.status_code}")
    try:
        body = response.json()
        results = body["results"]
        scores: list[float | None] = [None] * len(documents)
        for entry in results:
            index = int(entry["index"])
            if not 0 <= index < len(documents):
                # index 越界=出参形态异常（错位挂分比无分更危险）→ 节点兜底路径
                raise ValueError(f"rerank results index 越界：{index}")
            raw_score = entry["relevance_score"]
            issue = _rerank_score_issue(raw_score)
            if issue is not None:
                scores[index] = None
                AgentLog(
                    message=(
                        "rerank 分值非法置 None（无分不过滤、落库 null）："
                        f"type={type(raw_score).__name__} class={issue}"
                    ),
                    node="rerank_via_gateway",
                ).warning()
                continue
            scores[index] = float(raw_score)
        return scores
    except (KeyError, TypeError, ValueError, IndexError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"rerank 出参形态异常：{exc}") from exc


def _rerank_order_indices(
    scores: list[float | None], candidates: list[Candidate]
) -> list[int]:
    """按 relevance 降序的 index 序（None 分视为最低；稳定排序保同分原序）。"""
    return sorted(
        range(len(candidates)),
        key=lambda i: (scores[i] is not None, scores[i] if scores[i] is not None else 0.0),
        reverse=True,
    )


def _rerank_order(
    scores: list[float | None], candidates: list[Candidate]
) -> list[Candidate]:
    """按 relevance 降序重排（None 分视为最低；稳定排序保同分原序）。"""
    return [candidates[i] for i in _rerank_order_indices(scores, candidates)]


def _mount_rerank_scores(
    scores: list[float | None], candidates: list[Candidate]
) -> list[Candidate]:
    """rerank 分挂载（REQ-071）：沿用 `_rerank_order` 全序逐项拷贝并挂 `rerank_score`。

    **挂载不得改变排序**——index 序与 `_rerank_order` 同一谓词（同 helper），条目
    另存分值为内部键（供供给底线判断与 TurnRunner 落库）；返回拷贝，不改入参 dict。
    """
    return [
        {**candidates[i], "rerank_score": scores[i]}
        for i in _rerank_order_indices(scores, candidates)
    ]


def _supply_floor_params(kb_section: Any) -> tuple[bool, float, str]:
    """`kb.supply_floor` 读取（REQ-071，nacos-config §3 v1.59；缺省=不生效）。

    返回 (enabled, min_rerank_score, action)：`enabled` 严格布尔（`is True`）；`min`
    仅接受数字且钳制到 [0,1]（布尔/畸形回落 0.0=门条件关闭）；`action` 枚举
    `flag|drop`（非法回落 flag=只留痕不剔除）。spec 快照来自校验过的配置，本函数
    只做防御式回落。
    """
    floor = kb_section.get("supply_floor") if isinstance(kb_section, Mapping) else None
    if not isinstance(floor, Mapping):
        return (False, 0.0, "flag")
    enabled = floor.get("enabled") is True
    raw_min = floor.get("min_rerank_score")
    if isinstance(raw_min, bool) or not isinstance(raw_min, (int, float)):
        min_score = 0.0
    else:
        min_score = min(max(float(raw_min), 0.0), 1.0)
    raw_action = floor.get("action")
    action = raw_action if raw_action in ("flag", "drop") else "flag"
    return (enabled, min_score, action)


def _below_supply_floor(candidate: Candidate, min_score: float) -> bool:
    """KB 卡 rerank 分低于阈值判定（**单条无分不过滤**——无分不是不相关的证据）。"""
    raw = candidate.get("rerank_score")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return False
    return float(raw) < min_score


def _rerank_score_of(candidate: Candidate) -> float | None:
    """候选的 rerank 分（内部键）→ float|None（畸形/缺省=None——落库 null）。

    P1-1 纵深防御：与网关出口同一值域谓词（`_rerank_score_issue`）——NaN/±inf/
    越界/非数值一律 None（numeric(6,4) 不接 inf、NaN 污染标定数据）。
    """
    raw = candidate.get("rerank_score")
    if _rerank_score_issue(raw) is not None or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def cap_rerank_candidates(
    fused: list[Candidate], *, max_candidates: int = _DEFAULT_MAX_RERANK_CANDIDATES
) -> list[Candidate]:
    """rerank 输入基数上界截取（plan §4.3 / ARCH §4.1——R27 行为增量显式钉定）。

    合并超限按 origin 分轴截取：**KB 卡优先保入**（rerank 仅 KB 命中触发——KB 是
    rerank 的主要受益面，RRF 分与 web relevance 分数量级不可比、统一排序会系统性
    截光 KB 卡），余量由 web 按得分降序竞争；**被截者不进 rerank 不丢来源池**
    （来源池=candidates 全量；sources 事件只发 fused topN——供给面语义不变）；
    保留集维持原 fused 相对序（确定性与 fallback 排序面不受影响）。
    """
    if len(fused) <= max_candidates:
        return fused
    kb_cards = [item for item in fused if _is_kb_candidate(item)]
    web_cards = [item for item in fused if not _is_kb_candidate(item)]
    kb_cards = sorted(kb_cards, key=lambda item: float(item.get("score") or 0.0), reverse=True)
    web_cards = sorted(web_cards, key=lambda item: float(item.get("score") or 0.0), reverse=True)
    kb_take = kb_cards[:max_candidates]
    web_take = web_cards[: max(0, max_candidates - len(kb_take))]
    kept_ids = {id(item) for item in kb_take} | {id(item) for item in web_take}
    return [item for item in fused if id(item) in kept_ids]


def _kb_image_answer_enabled(kb_section: Any) -> bool:
    """`kb.image.answer_enabled` 严格布尔（缺节/缺键/非 true → false=G3 现状）。"""
    image = kb_section.get("image") if isinstance(kb_section, Mapping) else None
    return isinstance(image, Mapping) and image.get("answer_enabled") is True


def _source_item(candidate: Candidate, ref_no: int) -> dict[str, Any]:
    """候选 → §7.2 sources batch 条目（source_id 占位——TurnRunner 以行 id 回写）。

    KB 卡（B19 §4.3）：source_type="kb"、url=None（kb 来源无 URL——§2.5 示例）、
    kb_doc_id/kb_chunk_id **恒带**（§7.2 v1.30「KB 来源恒携带」）、title=heading
    尾段（kb_search 已投影）、score=RRF 分、snapshot_available 恒 False（KB 无快照）。
    web 卡形状零变化（kb_chunk_id 键可省——§7.2 v1.30「存量轮无此键按缺省 null 消费」
    可选键口径）。

    `rerank_score`（REQ-071）**不进本条目**（sources 事件/§2.5 sources[] 零字段变更，
    api.md v1.53）：rerank 分经独立内部信号 `emit_rerank_scores`（fuse_rerank 发射、
    TurnRunner 随同批 sources 落库 `sources.rerank_score`）。
    """
    score = candidate.get("score")
    if _is_kb_candidate(candidate):
        return {
            "source_id": str(uuid.uuid4()),
            "ref_no": ref_no,
            "source_type": "kb",
            "title": str(candidate.get("title") or ""),
            "url": None,
            "snippet": str(candidate.get("snippet") or ""),
            "score": float(score) if isinstance(score, (int, float)) else 0.0,
            "snapshot_available": False,
            "kb_doc_id": str(candidate.get("kb_doc_id")) if candidate.get("kb_doc_id") else None,
            "kb_chunk_id": str(candidate.get("chunk_id")) if candidate.get("chunk_id") else None,
        }
    return {
        "source_id": str(uuid.uuid4()),
        "ref_no": ref_no,
        "source_type": "web",
        "title": str(candidate.get("title") or candidate.get("url") or ""),
        "url": candidate.get("url"),
        "snippet": str(candidate.get("snippet") or ""),
        "score": float(score) if isinstance(score, (int, float)) else 0.0,
        "snapshot_available": False,
        "kb_doc_id": None,
    }


def _url_allowed(url: str) -> bool:
    """URL 协议白名单（api.md §7.2 安全面）：http/https 且带主机（绝对 URL）。"""
    parsed = urlparse(url)
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def _image_item(entry: Mapping[str, Any]) -> dict[str, Any] | None:
    """images_raw 描述符 → §7.2 images 条目（url 恒在；白名单键缺失或畸形则省略——
    不置 null 不伪造；类型门与 merge_dedupe.image_descriptor_from_candidate 对齐，
    池条目旁路 descriptor 塑形直进本函数，故同样收口）。

    **KB 分支（批 3，REQ-072）**：`origin="kb"` 条目 `url` 为同源相对路径
    `/api/v1/kb/images/{uuid}`（服务端模板生成，非外部 URL）；校验走固定形态
    `_KB_IMAGE_URL_RE` 而非 http/https 协议白名单（web 路径零变更）。
    """
    if entry.get("origin") == "kb":
        return _kb_image_item(entry)
    url = entry.get("url")
    if not isinstance(url, str) or not url or not _url_allowed(url):
        return None
    item: dict[str, Any] = {"url": url}
    for key in _IMAGE_ITEM_KEYS:
        value = entry.get(key)
        if key == "source_url":
            if isinstance(value, str) and value:
                item[key] = value
        elif key == "title":
            if isinstance(value, str) and value.strip():
                item[key] = value
        else:  # width/height：数值门（bool 冒充数值不收——同 merge_dedupe 口径）
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                item[key] = value
    return item


#: KB 图片条目 URL 固定形态（同源相对路径；请求中无用户可控路径片段）
_KB_IMAGE_URL_RE = re.compile(r"^/api/v1/kb/images/[0-9a-fA-F-]{36}$")


def _kb_image_item(entry: Mapping[str, Any]) -> dict[str, Any] | None:
    """KB 图片条目塑形（api.md v1.58：`origin:"kb"` + `ref_no`；url/width/height/title
    恒携带、`source_url` 省略不伪造）。形态非法 → None（不发射）。"""
    url = entry.get("url")
    ref_no = entry.get("ref_no")
    if not isinstance(url, str) or _KB_IMAGE_URL_RE.match(url) is None:
        return None
    if isinstance(ref_no, bool) or not isinstance(ref_no, int) or ref_no < 1:
        return None
    item: dict[str, Any] = {"url": url, "origin": "kb", "ref_no": ref_no}
    title = entry.get("title")
    if isinstance(title, str) and title.strip():
        item["title"] = title
    for key in ("width", "height"):
        value = entry.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            item[key] = value
    return item


def _kb_image_descriptor(
    descriptor: Any, candidate: Mapping[str, Any], ref_no: int
) -> dict[str, Any] | None:
    """KB 候选内部描述符 → select_images 条目形态（路径①/② 共用）。

    `url` 由服务端按固定模板生成（image_id 必须是合法 uuid）；`title` 取候选
    heading_path 尾段；width/height 仅 int 透传（防伪造，不置 null）。
    """
    if not isinstance(descriptor, Mapping):
        return None
    image_id = descriptor.get("image_id")
    try:
        normalized = str(uuid.UUID(str(image_id)))
    except (ValueError, AttributeError, TypeError):
        return None
    entry: dict[str, Any] = {
        "url": f"/api/v1/kb/images/{normalized}",
        "origin": "kb",
        "ref_no": ref_no,
    }
    title = candidate.get("title")
    if isinstance(title, str) and title.strip():
        entry["title"] = title
    for key in ("width", "height"):
        value = descriptor.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            entry[key] = value
    return entry


def select_images(
    fused: list[Candidate],
    images_raw: list[dict[str, Any]] | None,
    *,
    limit: int = IMAGES_MAX_COUNT,
    include_kb: bool = False,
) -> list[dict[str, Any]]:
    """选图（ARCH:413「按相关度取 3（OQ-6）」落地）——沿 fused 序取前 ≤limit 张：

    ① 主通道：直接读最终 fused 候选自带的 img_src（source_url=候选页，绑定真实）——
       descriptor 塑形复用 merge_dedupe.image_descriptor_from_candidate（单一事实源）；
       **KB 图（批 3，include_kb=true）**：同按 fused 序参与主通道竞争——
       `candidate["image"]`（路径①自身命中）+ `candidate["child_images"]`（路径②
       父节点命中带出），条目加 `origin:"kb"` + `ref_no`（指向该候选来源卡 [n]）；
    ② 次级池殿后补位：images_raw 余量（topN 截断外候选图 + Tavily query_images 池）按
       投影序填充（**KB 图优先于 web 次级池**——img-OQ-08 缺省裁决）；
    ③ 全程过滤：web URL 协议白名单 http/https（KB 走固定同源路径形态）、URL 去重
       （首见保留）、payload 只含白名单键（不置 null 不伪造）。

    `include_kb=false`（缺省 / `kb.image.answer_enabled=false` 投影）时 KB 描述符
    整体不进——web 路径逐字节现状（G3）。
    """
    pool = [entry for entry in (images_raw or []) if isinstance(entry, Mapping)]
    taken_urls: set[str] = set()
    selected: list[dict[str, Any]] = []

    def _consider(entry: Mapping[str, Any]) -> None:
        if len(selected) >= limit:
            return
        item = _image_item(entry)
        if item is None or item["url"] in taken_urls:
            return
        taken_urls.add(item["url"])
        selected.append(item)

    for index, candidate in enumerate(fused):  # 主通道：沿最终 fused 序
        if len(selected) >= limit:
            break
        if not isinstance(candidate, Mapping):
            continue
        ref_no = index + 1  # 与 emit_sources enumerate(fused, start=1) 同源
        if include_kb:
            kb_entry = _kb_image_descriptor(candidate.get("image"), candidate, ref_no)
            if kb_entry is not None:
                _consider(kb_entry)
            children = candidate.get("child_images")
            if isinstance(children, list):
                for child in children:
                    child_entry = _kb_image_descriptor(child, candidate, ref_no)
                    if child_entry is not None:
                        _consider(child_entry)
        descriptor = image_descriptor_from_candidate(dict(candidate))
        if descriptor is not None:
            _consider(descriptor)
    for entry in pool:  # 次级池殿后补位
        if len(selected) >= limit:
            break
        _consider(entry)
    return selected


async def fuse_rerank(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """融合重排节点：topN 截断 + KB 命中 rerank + 兜底 + sources 事件（最终集）。"""
    ensure_not_canceled(config)  # 节点边界感知协作式取消（R14②：跨子图注入面）
    fused_input = state.get("fused") or []
    query = str(state.get("query") or "")
    spec = state.get("spec")
    spec = spec if isinstance(spec, Mapping) else {}
    fast_section = spec.get("fast") if isinstance(spec, Mapping) else None
    top_n = (
        int(fast_section.get("fuse_top_n", _DEFAULT_FUSE_TOP_N))
        if isinstance(fast_section, Mapping) and fast_section.get("fuse_top_n")
        else _DEFAULT_FUSE_TOP_N
    )
    kb_section = spec.get("kb") if isinstance(spec, Mapping) else None
    rerank_timeout = (
        float(kb_section.get("rerank_timeout_s", _DEFAULT_RERANK_TIMEOUT_S))
        if isinstance(kb_section, Mapping)
        else _DEFAULT_RERANK_TIMEOUT_S
    )

    errors: list[dict[str, Any]] = []
    extra: dict[str, Any] | None = None
    # B19 基数上界（plan §4.3）：合并基数 > kb.max_rerank_candidates → rerank 前全局
    # 截取（KB 优先保入——见 cap_rerank_candidates docstring；被截者不丢来源池）
    kb_section = kb_section if isinstance(kb_section, Mapping) else {}
    max_candidates_value = kb_section.get("max_rerank_candidates")
    max_candidates = (
        int(max_candidates_value)
        if isinstance(max_candidates_value, int) and not isinstance(max_candidates_value, bool) and max_candidates_value > 0
        else _DEFAULT_MAX_RERANK_CANDIDATES
    )
    fused_input = cap_rerank_candidates(fused_input, max_candidates=max_candidates)
    rerank_ok = False
    if has_kb_hit(fused_input):
        configurable = (config or {}).get("configurable") or {}
        mapping = configurable.get("model_mapping")
        mapping = mapping if isinstance(mapping, Mapping) else MODEL_MAPPING_CONFIG
        alias = str(mapping.get("rerank") or MODEL_MAPPING_CONFIG["rerank"])
        # REQ-074 W1：rerank 输入形态键控（§3 v1.68）——缺省 title=「title or url」
        # 逐字节现状；title_content 态 KB 卡=「标题链+正文前 N 字符」、web 卡维持
        # title（与门内 kb_gate preview 同批切换——两消费点单一事实源）
        rerank_mode, rerank_max_chars = rerank_input_params(kb_section)
        documents = [
            rerank_document_for(item, mode=rerank_mode, max_chars=rerank_max_chars)
            for item in fused_input
        ]
        try:
            scores = await rerank_via_gateway(
                query, documents, model_alias=alias, timeout_s=rerank_timeout
            )
            # REQ-071：rerank 分挂载（内部键 rerank_score）——**不改变排序**（同一
            # index 序谓词），供供给底线与 TurnRunner 落库使用
            fused = _mount_rerank_scores(scores, fused_input)[:top_n]
            rerank_ok = True
        except Exception as exc:
            # 兜底：按 origin 得分降序（不终止）；**不置 FastState.degraded**（§6.2 v1.41
            # 二分口径：机制兜底不属 api.md §7.2 degraded_reason 枚举任一语义，置位会被
            # TurnRunner._finish_completed 一律派生为 source_failure 误标正常轮——update
            # 语义对齐 fast_rewrite._fallback_update 先例）；观测面 = stage(search, done)
            # extra + state.errors[] + AgentLog WARN 埋点（留痕不丢、只记不吞）
            fused = _sort_by_score(fused_input)[:top_n]
            errors = [{"stage": "search", "reason": "rerank_fallback"}]
            extra = {"fallback": "rerank_fallback"}
            AgentLog(
                message=(
                    f"fuse_rerank rerank 失败兜底（reason=rerank_fallback，按源分排序，"
                    f"不置 degraded）：{type(exc).__name__}: {str(exc)[:200]}"
                ),
                graph="fast",
                node="fuse_rerank",
            ).warning()
    else:
        fused = fused_input[:top_n]  # 常态直通（零 KB 卡零 rerank 调用——门控保持）

    # ---- REQ-071 KB 供给硬底线（plan §3.2；先截断后过滤，仅 KB 卡受控）----
    # 生效三条件：enabled=true ∧ min_rerank_score>0 ∧ **本轮 rerank 实际跑成功**；
    # rerank 未跑/失败/超时/单条无分 → 不过滤（「检索失败不是零命中」，无分不是
    # 不相关的证据）。web 卡零触碰。flag 档唯一留痕=errors[] kb_low_relevance
    # （api.md v1.53：载荷 {code, stage:"search", count}，count=低于阈值 KB 卡数；
    # **契约无 extra.supply_floor 键，不新增**；不置 degraded）。drop 档剔除的卡
    # 不进 fused/不进 sources（ref_no 编号一致性同 B15 drop 先例）。
    dropped_kb_count = 0
    floor_enabled, floor_min, floor_action = _supply_floor_params(kb_section)
    if rerank_ok and floor_enabled and floor_min > 0:
        low_indices = [
            index
            for index, item in enumerate(fused)
            if _is_kb_candidate(item) and _below_supply_floor(item, floor_min)
        ]
        if low_indices and floor_action == "drop":
            dropped = set(low_indices)
            fused = [item for index, item in enumerate(fused) if index not in dropped]
            dropped_kb_count = len(low_indices)
            AgentLog(
                message=(
                    f"KB 供给底线 drop：剔除 {dropped_kb_count} 张低于阈值的 KB 卡"
                    f"（min_rerank_score={floor_min}）"
                ),
                graph="fast",
                node="fuse_rerank",
            ).warning()
        elif low_indices:
            # flag 档：一条/低分 KB 卡——aggregate_diagnostics 按 (code, stage) 出现
            # 次数聚合，最终 done.diagnostics/REST errors 形态 =
            # {code:"kb_low_relevance", stage:"search", count:低分卡数}
            errors.extend(
                {"code": "kb_low_relevance", "detail": {"stage": "search"}}
                for _ in low_indices
            )
            AgentLog(
                message=(
                    f"KB 供给底线 flag：{len(low_indices)} 张 KB 卡低于阈值"
                    f"（min_rerank_score={floor_min}，不剔除仅留痕）"
                ),
                graph="fast",
                node="fuse_rerank",
            ).warning()

    # B19 kb_only 零候选兜底留痕（plan §4.4）：确定性 gate 判不足且路由 kb_only 且
    # 纠错将触发 → errors kb_only_fallback_web（纠错回边补 web；不置 degraded——
    # kb_only 零源 500101 对显式指令不友好，安全侧兜底转 web）
    if not kb_supply_verdict(dict(state) | {"fused": fused_input}):
        if resolve_kb_route(state, spec) == "kb_only":
            errors.append({"stage": "search", "reason": "kb_only_fallback_web"})
            AgentLog(
                message="kb_only 路由 KB 零供给（确定性 gate 不足）——纠错回边补 web",
                graph="fast",
                node="fuse_rerank",
            ).warning()

    # REQ-071：供给底线 drop 使 kb_only 轮 KB 卡全灭（plan §3.2(c) 显式边界）——
    # 沿既有 kb_only_fallback_web 留痕与纠错回边（不新造终止态、不走 500101）。
    # **前提（P2-5 评审降调）**：纠错回边受 route_after_fuse→kb_supply_verdict 的
    # `correction_enabled` 与轮帽约束——`correction_enabled=true` ∧ correction_round==0
    # 时 resolve_kb_route 才保留 kb_only 并触发本留痕/回边；**纠错关闭（缺省灰度）或
    # 轮帽命中时 kb_only 已被降级 hybrid**（本块不触发、无 kb_only_fallback_web），
    # 若单 KB 供给且全部被 drop，零源直达 synthesis 走 500101（SynthesisError 零源
    # 收束——既有语义，非本过滤新造终止态）。
    # 既有判定基于 rerank 前输入不感知本过滤，此处按过滤后 fused 补判；去重防双条。
    if dropped_kb_count and resolve_kb_route(state, spec) == "kb_only":
        remaining_kb = any(_is_kb_candidate(item) for item in fused)
        already_traced = any(
            entry.get("reason") == "kb_only_fallback_web" for entry in errors
        )
        if not remaining_kb and not already_traced:
            errors.append({"stage": "search", "reason": "kb_only_fallback_web"})
            AgentLog(
                message="kb_only 路由 KB 卡全被供给底线剔除——纠错回边补 web",
                graph="fast",
                node="fuse_rerank",
            ).warning()

    fused = truncate_snippets(fused)
    # REQ-071：rerank 分内部信号（零 SSE）——分值与紧随其后的 sources batch 按 index
    # 对位；仅 rerank 成功轮发射（未跑/失败=无信号 → 落库 null）。sources 事件 payload
    # 零字段变更（api.md v1.53：rerank_score 仅库内不暴露）。
    if rerank_ok:
        emit_rerank_scores([_rerank_score_of(item) for item in fused])
    emit_sources(
        batch=[_source_item(candidate, ref_no) for ref_no, candidate in enumerate(fused, start=1)],
        total=len(fused),
    )
    # A6：images 事件（可选）紧邻 sources 之后发射——§7.4 快速序列 sources → images(可选)
    # → stage(write,running)；无图不发（过滤后为空=轮内零 images 事件，合法）。
    # 批 3：`kb.image.answer_enabled=true` 才接收 KB 描述符（路径①/②）；false 时
    # KB 图整体不进、事件面逐字节现状（G3）。
    images = select_images(
        fused,
        state.get("images_raw") or [],
        include_kb=_kb_image_answer_enabled(kb_section),
    )
    # B15 图片收口：images 出侧逐条 url_guard 全判据（url + source_url——此前只查主
    # url 协议白名单）；拒收条目剔除（topN 已选不回补——安全优先），errors url_rejected
    # 留痕；护栏动作不置 degraded（枚举封闭面零触碰）
    spec = state.get("spec")
    guards = load_content_guard_config(spec if isinstance(spec, Mapping) else None)
    if images and guards.url_guard is not None:
        images, image_errors = await filter_image_items(images, guards.url_guard, stage="search")
        errors.extend(image_errors)
    if images:
        emit_images(images)
    if extra is not None:
        # 措辞二分口径（§6.2 v1.41）：机制兜底 ≠ degraded 枚举内的「降级」，detail 不出现
        # 「降级」字样，避免观测面把 done.degraded=false 的兜底读成降级。
        emit_stage("search", "done", detail="rerank 失败兜底：按源分排序", extra=extra)
    update: dict[str, Any] = {"fused": fused}
    if errors:
        update["errors"] = errors  # 机制兜底：零 degraded 键（对齐 _fallback_update 先例）
    else:
        update["degraded"] = False
    return update
