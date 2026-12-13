"""merge_dedupe 节点（B3 节点 2/5——ARCH §4.1「纯函数，不失败」；例外批次与 web_search
同批测试——DEV §5.5 闭式例外，DoD 证据独立取证）。

职责：URL 归并去重（保首见序）+ origin 合并为列表（保留 KB 标记）+ **候选图片投影
`images_raw`（A6，REQ-004）** + **RRF 融合收口（B19，plan §4.2——`rrf_fuse_kb` 纯
函数：跨 query×通道 RRF(k=60) 累计 + type_weights 题型权重分轴 + 同章节归并留最高分
+ kb_fuse_top_k=20 截取；ADR-017 决策②「跨 query×通道合并」要求全副本完成后的单点，
本节点=fast 子图唯一汇聚节点〔WS→MG←KS 图拓扑既有〕）**。短路语义：全部副本零候选
且 errors 含**真源失败** → 抛 SearchChainUnavailable → TurnRunner 短路 500201
（synthesis 前短路——A1 情形 3）。**KB 语义性条目豁免**（`_KB_SEMANTIC_REASONS`：
kb_corpus_empty/kb_es_unavailable/kb_vector_unavailable/kb_vector_disabled/
kb_only_fallback_web——**KB 通道失败允许 web 兜底（语义性条目豁免短路）**，路由/
通道留痕非源调用失败）：此类条目只随 errors[] 留痕（既有形态保留），零候选放行到
fuse_rerank 纠错回边（gate 判不足 → Send("rewrite") 补 web——与 kb_search.py「强制
hybrid 由路由降级与纠错回边承载」、kb_route.py「零候选兜底=纠错回边一次补 web」
同谓词）；避免 kb_only/kb_first 用户显式「只查我的文档」时拿到「全部搜索源失败」错。

归并结果写入 `fused`（去重后的候选集）——B3 节点 4/5 fuse_rerank 读入该键按 §4.1 公式
产出最终集并发射 sources 事件（发射点=最终集定序后，ref_no 首现冻结）。images_raw
填充点选本节点（扇出汇聚单点写——Send 并行副本对非 reducer 键的写入不确定，web_search
不写）；fuse_rerank 消费其选图发射 images 事件（≤3 张，§7.4 sources 与 write 之间）。
**web 侧 URL 归并逐字节不变**（负例不变式：零 KB 候选轮 merge_dedupe 输出与现状全等
——KB 段殿后于 web 段，rerank 重排归 fuse_rerank）。KB 候选（无 url）不再静默丢
（plan §4.2——URL 归并主路径旁路）。
纯函数：不失败语义（畸形输入归一空集，绝不抛——短路仅由链失败语义触发）。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from langchain_core.runnables import RunnableConfig

from app.agent.guards import ensure_not_canceled
from app.agent.nodes.kb_literal_vet import literal_entry_hits
from app.agent.tools.registry import SearchChainUnavailable

__all__ = [
    "LiteralBoostParams",
    "MergeQualityParams",
    "SIBLING_ATTACH_MAX_CHARS",
    "extract_images",
    "image_descriptor_from_candidate",
    "is_caption_card",
    "merge_candidates",
    "merge_dedupe",
    "merge_quality_params",
    "rrf_fuse_kb",
]

#: KB 语义性 errors.reason（**KB 通道失败允许 web 兜底（语义性条目豁免短路）**——
#: 路由/通道留痕非源调用失败；零候选放行到纠错回边补 web——plan §4.4 兜底同谓词。
#: kb_only_fallback_web 为 fuse_rerank 的 kb_only 兜底留痕，随 Send("rewrite",
#: dict(state)) 带入纠错第二趟——漏豁免会误抛 500201）
_KB_SEMANTIC_REASONS: frozenset[str] = frozenset(
    {
        "kb_corpus_empty",
        "kb_es_unavailable",
        "kb_vector_unavailable",
        "kb_vector_disabled",
        "kb_only_fallback_web",
    }
)


def _has_real_source_failure(errors: Any) -> bool:
    """errors 是否含 KB 语义性条目之外的真源失败（短路判定谓词）。

    KB 语义性条目（`_KB_SEMANTIC_REASONS`）豁免；非 Mapping 条目保守按真失败计
    （不猜不吞——短路语义维持）。
    """
    for error in errors if isinstance(errors, list) else []:
        if isinstance(error, Mapping) and error.get("reason") in _KB_SEMANTIC_REASONS:
            continue
        return True
    return False


def merge_candidates(candidates: Any) -> list[dict[str, Any]]:
    """URL 归并去重：保首见项字段、origin 合并为列表（保序去重，KB 标记保留）。

    不失败语义：非 dict 项 / 缺 url 项静默丢弃（畸形输入归一空集）。
    图片字段（img_src/query_images 等透传键）随首见项字段整体保留。
    """
    merged: list[dict[str, Any]] = []
    by_url: dict[str, dict[str, Any]] = {}
    for item in candidates if isinstance(candidates, list) else []:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url:
            continue
        origin = item.get("origin")
        existing = by_url.get(url)
        if existing is not None:
            if origin and origin not in existing["origin"]:
                existing["origin"].append(origin)
            continue
        entry = {**item, "origin": [origin] if origin else []}
        by_url[url] = entry
        merged.append(entry)
    return merged


def image_descriptor_from_candidate(candidate: dict[str, Any]) -> dict[str, Any] | None:
    """候选 → api.md §7.2 images 条目描述符（url 恒在；source_url/title/width/height
    键可省——v1.12 钉文字：上游缺则省略该键，不置 null、不伪造）。

    img_src 非字符串（畸形上游）→ None（该候选不产图）。
    """
    img_src = candidate.get("img_src")
    if not isinstance(img_src, str) or not img_src.strip():
        return None
    item: dict[str, Any] = {"url": img_src}
    source_url = candidate.get("url")
    if isinstance(source_url, str) and source_url:
        item["source_url"] = source_url  # 图片来源页 = 候选页（主通道逐条附带，绑定真实）
    title = candidate.get("title")
    if isinstance(title, str) and title.strip():
        item["title"] = title
    for src_key, dst_key in (("img_width", "width"), ("img_height", "height")):
        value = candidate.get(src_key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            item[dst_key] = value
    return item


def extract_images(candidates: Any) -> list[dict[str, Any]]:
    """候选图片投影（A6 images_raw 填充——ARCH §4.1「搜索附带图片」）：

    ① 候选附带 img_src（SearXNG 主通道）保归并序在前（source_url=候选页，绑定真实）；
    ② query_images 池（Tavily 顶层 images——无逐条来源页绑定）殿后，条目只带
       url/title，**不伪造 source_url**。
    不失败语义：非 dict 项/池条目静默跳过；协议过滤与 ≤3 截断归 fuse_rerank 选图面。
    """
    out: list[dict[str, Any]] = []
    for item in candidates if isinstance(candidates, list) else []:
        if not isinstance(item, dict):
            continue
        descriptor = image_descriptor_from_candidate(item)
        if descriptor is not None:
            out.append(descriptor)
    for item in candidates if isinstance(candidates, list) else []:
        if not isinstance(item, dict):
            continue
        for entry in item.get("query_images") or []:
            if not isinstance(entry, dict):
                continue
            url = entry.get("url")
            if not isinstance(url, str) or not url:
                continue
            pool_item: dict[str, Any] = {"url": url}
            title = entry.get("title")
            if isinstance(title, str) and title.strip():
                pool_item["title"] = title
            out.append(pool_item)
    return out


def rrf_fuse_kb(
    kb_candidates: Any,
    *,
    rrf_k: int = 60,
    kb_fuse_top_k: int = 20,
    weights: tuple[float, float] | list[float] = (0.5, 0.5),
    merge_params: "MergeQualityParams | None" = None,
    literal_boost: "LiteralBoostParams | None" = None,
) -> list[dict[str, Any]]:
    """KB 候选 RRF 融合（plan §4.2 纯函数；ADR-017 决策②——跨 query×通道合并）。

    ① 归并键 (kb_doc_id, chunk_id)：跨 query×通道同 chunk 累计
       `score = Σ_channels Σ_queries w_channel × 1/(rrf_k + rank_i)`
       （w_channel = type_weights[query_type] 的 [bm25_w, vec_w] 分轴——调用方按
       query_type 选行传入）；
    ② 同章节归并：同 kb_doc_id 且 heading_path 去叶端同前缀的兄弟块组内保留
       N 张（`merge_params.merge_group_keep` 缺省 1=仅留最高分现状——G059 同标题
       兄弟块收敛面保持；REQ-074 W2）；`merge_image_exempt=true` 时 `kind=image`
       /`image_id` 标记的 caption chunk 不参与同父前缀互斥（不占组内名额、不被互斥
       丢弃），但组内至多 `MERGE_IMAGE_EXEMPT_GROUP_MAX` 张——超限后**不占 keep_n
       名额、直接落组内丢弃留痕**（诊断键 `merge_drop_reason` 区分「超限豁免」与
       常规互斥，修复轮 2 语义收紧：不参与互斥消耗名额，防高位 caption 挤掉同组
       文本卡）；`sibling_attach_max>0` 时幸存卡按组挂接被互斥/超限豁免的兄弟块
       （优先 caption，单附件字符上限 `SIBLING_ATTACH_MAX_CHARS`、全轮合计上限
       `SIBLING_ATTACH_TOTAL_MAX_CHARS`——修复轮 P3-6 总量闸，先到先得截断；剩余
       预算 < `SIBLING_ATTACH_MIN_REMAINING_CHARS` 的碎片窗不挂）作为附件随卡进
       synthesis（**附件不新增 sources 卡、不占 ref_no、SSE 零新事件**）；
    ③ REQ-074 W3 `literal_boost` 专名必现（RRF 后、kb_fuse_top_k 截取前——契约
       §3 v1.68 落地位置）：`action=demote` 把「无任一专名匹配形命中」的卡排到窗口
       尾部（稳定分区 + 内部诊断标记键 `literal_boost:"demote"`）；`action=drop`
       剔除不占 ref_no（B15 drop 先例）。**安全侧前置在调用方执行**（零 term /
       term 未检查 / `literal_vet.state != present` → 不传本参数=机制不生效——
       「失败不是零命中」纪律）；逐条目命中判定复用 `literal_entry_hits`（零 LLM
       零 IO）；
    ④ 截取 kb_fuse_top_k 进融合段（降序保序）。

    **执行序（修复轮 2 评审 P2）**：① 融合 → ② 同章节归并 → ③ 专名必现分区/剔除
    → ②b 兄弟挂接 → ④ 截取。挂接在专名必现之后：drop 档被剔除卡不消耗附件总量
    预算、demote 档预算按 demote 后序（命中卡优先）分配。

    `merge_params=None` ∧ `literal_boost=None`（缺省）= 现状逐字节 G3（每组 1 张、
    caption 参与互斥、零挂接、零重排、零新键）。
    不失败语义：非 dict 项/缺 chunk_id 项静默跳过（畸形输入归一空集——本模块纪律）。
    """
    aggregated: dict[tuple[str, str], dict[str, Any]] = {}
    for item in kb_candidates if isinstance(kb_candidates, list) else []:
        if not isinstance(item, Mapping):
            continue
        chunk_id = item.get("chunk_id")
        doc_id = item.get("kb_doc_id")
        if not chunk_id or not doc_id:
            continue
        channel = str(item.get("channel") or "bm25")
        rank = item.get("channel_rank")
        rank = rank if isinstance(rank, int) and rank >= 1 else 1
        weight = weights[0] if channel == "bm25" else weights[1]
        contribution = float(weight) / (rrf_k + rank)
        key = (str(doc_id), str(chunk_id))
        entry = aggregated.get(key)
        if entry is None:
            entry = {**dict(item), "score": 0.0}
            aggregated[key] = entry
        entry["score"] = float(entry.get("score") or 0.0) + contribution

    cards = sorted(
        aggregated.values(),
        key=lambda card: float(card.get("score") or 0.0),
        reverse=True,
    )

    params = merge_params if merge_params is not None else MergeQualityParams()
    keep_n = max(1, int(params.merge_group_keep)) if params.merge_group_keep >= 1 else 1
    exempt_images = params.merge_image_exempt is True
    attach_max = params.sibling_attach_max if params.sibling_attach_max >= 1 else 0

    # ② 同章节归并（同 kb_doc_id + heading_path 去叶端同前缀组内保留 N 张——cards
    # 已降序，首见即最高分；REQ-074 W2：缺省 keep=1/exempt=false/attach=0=现状逐字节）
    kept: list[dict[str, Any]] = []
    dropped_by_group: dict[tuple[str, tuple[str, ...]], list[dict[str, Any]]] = {}
    group_counts: dict[tuple[str, tuple[str, ...]], int] = {}
    # P3-5 豁免 caption 组内计数 + 修复轮 2（评审 P2）超限语义收紧：超
    # MERGE_IMAGE_EXEMPT_GROUP_MAX（第 4 张起）**不占组内 keep_n 名额**、直接落组内
    # 丢弃留痕（诊断键 merge_drop_reason 区分「超限豁免」与常规互斥）——不参与互斥
    # 消耗名额，防高位 caption 挤掉同组文本卡（sibling_attach_max=0 时正文会直接丢）。
    exempt_counts: dict[tuple[str, tuple[str, ...]], int] = {}
    for card in cards:
        path = card.get("heading_path")
        prefix = tuple(str(seg) for seg in path[:-1]) if isinstance(path, list) and path else ()
        prefix_key = (str(card.get("kb_doc_id") or ""), prefix)
        caption = exempt_images and is_caption_card(card)
        if prefix and caption:
            if exempt_counts.get(prefix_key, 0) < MERGE_IMAGE_EXEMPT_GROUP_MAX:
                # 豁免支（上限内）：不占组内名额、不被互斥
                exempt_counts[prefix_key] = exempt_counts.get(prefix_key, 0) + 1
                kept.append(card)
                continue
            # 超限豁免支：直接丢弃留痕（不进 keep_n 互斥判定——不挤同组文本卡）
            if attach_max:
                dropped = dict(card)
                dropped["merge_drop_reason"] = "exempt_over_limit"
                dropped_by_group.setdefault(prefix_key, []).append(dropped)
            continue
        if prefix:
            if group_counts.get(prefix_key, 0) >= keep_n:
                if attach_max:
                    dropped = dict(card)
                    dropped["merge_drop_reason"] = "mutex"
                    dropped_by_group.setdefault(prefix_key, []).append(dropped)
                continue
            group_counts[prefix_key] = group_counts.get(prefix_key, 0) + 1
        kept.append(card)

    # ③ REQ-074 W3 专名必现（RRF 后、kb_fuse_top_k 截取前——安全侧前置由调用方把关）
    # **修复轮 2（评审 P2）执行序**：分区/剔除先于 ②b 兄弟挂接——drop 档被剔除卡
    # 不消耗 SIBLING_ATTACH_TOTAL_MAX_CHARS 预算（否则注定被丢的卡先占额度、饿死
    # 幸存命中卡）；demote 档预算按 demote 后序（命中卡优先）分配。
    if literal_boost is not None and literal_boost.terms and kept:
        hits = literal_entry_hits(literal_boost.terms, kept)
        if literal_boost.action == "drop":
            kept = [card for card, hit in zip(kept, hits) if hit]
        else:  # demote（含枚举外回落——validator 拒收之外的运行面第二道防线）
            # 两支统一浅拷贝口径：命中/miss 卡均非原 dict——同一返回列表内
            # provenance 一致，下游就地写不串内部聚合对象）
            hit_cards: list[dict[str, Any]] = []
            miss_cards: list[dict[str, Any]] = []
            for card, hit in zip(kept, hits):
                copied = dict(card)
                if hit:
                    hit_cards.append(copied)
                else:
                    copied["literal_boost"] = "demote"
                    miss_cards.append(copied)
            kept = hit_cards + miss_cards  # 稳定分区：命中卡原序在前、miss 垫尾

    # ②b 兄弟挂接（REQ-074 W2 第二段，执行序后于 ③ 专名必现）：幸存卡挂同节被
    # 互斥/超限豁免兄弟（优先 caption）；(kb_doc_id, 完整 heading_path) 去重——
    # 同块不重复挂接、不挂自身
    if attach_max and dropped_by_group and kept:
        seen_blocks: set[tuple[str, str]] = {
            (str(card.get("kb_doc_id") or ""), _block_path_key(card)) for card in kept
        }
        # P3-6：总量闸状态（全轮累计，先到先得；末条按余量截短）
        attached_total_chars = 0
        for card in kept:
            if (
                SIBLING_ATTACH_TOTAL_MAX_CHARS - attached_total_chars
                < SIBLING_ATTACH_MIN_REMAINING_CHARS
            ):
                break  # 闸满或仅剩碎片预算（修复轮 2 评审 P3）——不再挂接
            path = card.get("heading_path")
            prefix = (
                tuple(str(seg) for seg in path[:-1]) if isinstance(path, list) and path else ()
            )
            prefix_key = (str(card.get("kb_doc_id") or ""), prefix)
            drops = dropped_by_group.get(prefix_key)
            if not drops:
                continue
            ordered = sorted(
                drops,
                key=lambda item: 0 if is_caption_card(item) else 1,  # caption 优先（稳定）
            )
            attachments: list[dict[str, Any]] = []
            for sibling in ordered:
                if len(attachments) >= attach_max:
                    break
                remaining = SIBLING_ATTACH_TOTAL_MAX_CHARS - attached_total_chars
                if remaining < SIBLING_ATTACH_MIN_REMAINING_CHARS:
                    break  # 闸满或碎片预算——本轮后续附件不再挂接
                # 超限豁免 caption 与同节文本块共享 heading_path——块键会撞「已挂
                # 块/自身」判定（caption 是独立 chunk，其内容正是要随附件进
                # synthesis 的素材）；其去重键改 chunk 级命名空间（仍防同 chunk
                # 重复挂接、不占 kept 供给窗名额）
                if sibling.get("merge_drop_reason") == "exempt_over_limit":
                    block_key = (
                        str(sibling.get("kb_doc_id") or ""),
                        f"exempt_caption:{sibling.get('chunk_id')}",
                    )
                else:
                    block_key = (str(sibling.get("kb_doc_id") or ""), _block_path_key(sibling))
                if block_key in seen_blocks:
                    continue  # 不挂自身/已挂块
                content = str(sibling.get("content") or "")[:SIBLING_ATTACH_MAX_CHARS]
                content = content[:remaining]  # P3-6：末条按余量截短（先到先得）
                seen_blocks.add(block_key)
                attached_total_chars += len(content)
                attachments.append(
                    {
                        "chunk_id": sibling.get("chunk_id"),
                        "title": str(sibling.get("title") or ""),
                        "content": content,
                    }
                )
            if attachments:
                card["sibling_attachments"] = attachments

    return kept[:max(1, int(kb_fuse_top_k))] if kb_fuse_top_k > 0 else []


def _block_path_key(card: Mapping[str, Any]) -> str:
    """块级去重键（kb_doc_id 之外的另一半：完整 heading_path join——同块判定）。"""
    path = card.get("heading_path")
    if isinstance(path, (list, tuple)):
        return " > ".join(str(seg) for seg in path)
    return ""


@dataclass(frozen=True)
class MergeQualityParams:
    """§3 v1.68 检索质量优化键组·归并段三键安全读取结果（REQ-074 W2）。

    缺省全=现状逐字节 G3：keep=1（每组仅留最高分 1 张）/ image_exempt=false
    （caption 参与互斥）/ sibling_attach_max=0（不挂接）。validator 拒收之外的
    运行面第二道防线——畸形回落缺省。
    """

    merge_group_keep: int = 1
    merge_image_exempt: bool = False
    sibling_attach_max: int = 0


@dataclass(frozen=True)
class LiteralBoostParams:
    """§3 v1.68 专名必现融合段判定入参（REQ-074 W3——已过安全侧前置的激活态）。

    `terms` 非空且 vet state==present 由调用方（kb_gate）把关后才构造本参数；
    `action` ∈ {demote, drop}（枚举外运行面回落 demote）。None（缺省）=融合段
    零新增行为（现状逐字节 G3）。
    """

    action: str = "demote"
    terms: tuple[str, ...] = ()


#: 幸存卡兄弟挂接单附件字符上限（REQ-074 W2 代码常量——配置三分法：纯逻辑阈值
#: 收敛常量模块非 Nacos 键；Lost in the Middle 上下文膨胀风险由条数+字符双上限约束）
SIBLING_ATTACH_MAX_CHARS = 400

#: 附件总量闸（REQ-074 修复轮 P3-6）：一轮全部兄弟附件 content 合计字符上限——
#: sibling_attach_max=10/卡 × 400 字符 × kb_fuse_top_k=20 卡最坏 ~80k 字符进
#: synthesis 提示词无总量约束；闸在挂接装配处先到先得截断（末条按余量截短）。
#: 落点依据：挂接装配点（本模块 rrf_fuse_kb）是附件唯一生成处——在此截断即最小
#: 侵入，synthesis 侧无需再感知预算；纯逻辑阈值按配置三分法收敛常量模块。
SIBLING_ATTACH_TOTAL_MAX_CHARS = 8000

#: 附件总量闸末条碎片阈值（修复轮 2 评审 P3）：剩余预算 < 本值时不再挂接——
#: 避免为几十字符正文多起一行上下文（总量闸满前也允许在尾部碎片窗提前收束）。
SIBLING_ATTACH_MIN_REMAINING_CHARS = 50

#: 豁免 caption 组内上限（REQ-074 修复轮 P3-5；修复轮 2 语义收紧）：merge_image_exempt
#: =true 时 caption 不占 merge_group_keep 名额，但同一父前缀组内最多保留本值张——
#: 超限后**直接落组内丢弃留痕**（不占 keep_n 名额、不参与互斥消耗名额，防高位
#: caption 挤掉同组文本卡；探针实证「同节 20 张 caption 全灌 20 窗」的上下文膨胀面
#: 收敛；缺省 exempt=false 时本常量全路径不参与）。
MERGE_IMAGE_EXEMPT_GROUP_MAX = 3


def is_caption_card(card: Mapping[str, Any]) -> bool:
    """caption chunk 识别（REQ-074 W2）：`kind=="image"`（ES node_kinds 派生投影）
    或 `image_id` 在场（pg meta 第八键投影）——两通道行投影的统一判据（键可省
    不伪造：普通文本 chunk 零键）。"""
    if not isinstance(card, Mapping):
        return False
    if card.get("kind") == "image":
        return True
    return bool(card.get("image_id"))


def merge_quality_params(kb_section: Any) -> MergeQualityParams:
    """§3 v1.68 归并段三键安全读取（`merge_group_keep` 1~5 / `merge_image_exempt`
    严格布尔 / `sibling_attach_max` 0~10；畸形回落缺省=现状逐字节——validator
    拒收之外的运行面第二道防线）。"""
    section = kb_section if isinstance(kb_section, Mapping) else {}

    def _bounded_int(key: str, low: int, high: int, default: int) -> int:
        raw = section.get(key)
        if isinstance(raw, bool) or not isinstance(raw, int):
            return default
        return raw if low <= raw <= high else default

    raw_exempt = section.get("merge_image_exempt")
    return MergeQualityParams(
        merge_group_keep=_bounded_int("merge_group_keep", 1, 5, 1),
        merge_image_exempt=raw_exempt is True,
        sibling_attach_max=_bounded_int("sibling_attach_max", 0, 10, 0),
    )


def _is_kb_candidate(item: Any) -> bool:
    """KB 候选判定（origin == "kb" 或 origin 列表含 "kb"——fuse_rerank.has_kb_hit
    同判据单一形态）。"""
    if not isinstance(item, Mapping):
        return False
    origin = item.get("origin")
    if origin == "kb":
        return True
    return isinstance(origin, list) and "kb" in origin


def merge_dedupe(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """归并节点：web URL 归并（逐字节现状）+ KB RRF 融合段殿后 + images_raw 投影；
    全源失败短路（500201 路径——KB 通道语义性条目豁免，见 `_has_real_source_failure`）。

    sources 事件不在本节点发射（发射点=fuse_rerank——最终集经 topN/rerank 定序后
    ref_no 首现冻结，§7.2）；images 事件同样不在本节点发射（选图沿 fused 序，
    归 fuse_rerank——§7.4 发射位在其后）。
    """
    ensure_not_canceled(config)  # 节点边界感知协作式取消（R14②：跨子图注入面）
    candidates = state.get("candidates") or []
    errors = state.get("errors") or []
    if not candidates and _has_real_source_failure(errors):
        # 全部副本零候选且确有真源失败——synthesis 前短路（事件由 TurnRunner 出，
        # 图不发 error）；KB 通道语义性条目（语料空/通道态）豁免，放行纠错回边
        raise SearchChainUnavailable("全部搜索源调用失败——本轮 search 无候选，synthesis 前短路")
    kb_candidates = [item for item in candidates if _is_kb_candidate(item)]
    if not kb_candidates:
        # 负例不变式（plan §4.2）：零 KB 候选 → 输出与现状（纯 URL 归并）全等
        merged = merge_candidates(candidates)
        return {"fused": merged, "images_raw": extract_images(merged)}
    spec = state.get("spec")
    spec = spec if isinstance(spec, Mapping) else {}
    kb_section = spec.get("kb") if isinstance(spec, Mapping) else None
    kb_section = kb_section if isinstance(kb_section, Mapping) else {}
    rrf_value = kb_section.get("rrf_k")
    rrf_k = rrf_value if isinstance(rrf_value, int) and rrf_value > 0 else 60
    fuse_value = kb_section.get("kb_fuse_top_k")
    kb_fuse_top_k = fuse_value if isinstance(fuse_value, int) and fuse_value > 0 else 20
    weights_map = kb_section.get("type_weights")
    weights_map = weights_map if isinstance(weights_map, Mapping) else {}
    query_type = str(state.get("query_type") or "other")
    pair = weights_map.get(query_type)
    pair = pair if isinstance(pair, (list, tuple)) and len(pair) == 2 else (0.5, 0.5)
    web_candidates = [item for item in candidates if not _is_kb_candidate(item)]
    # REQ-074 W2/W3（§3 v1.68）：归并段三键 + 融合段专名必现键控消费——**fast 主链
    # 融合段 literal_boost 恒 None**（term 未检查=语料字面验证仅在 gate 轮执行，
    # 安全侧硬约束「term 未检查 → 不生效」→ 主链不激活；激活面=kb_gate 管线）
    merged = merge_candidates(web_candidates) + rrf_fuse_kb(
        kb_candidates,
        rrf_k=rrf_k,
        kb_fuse_top_k=kb_fuse_top_k,
        weights=pair,
        merge_params=merge_quality_params(kb_section),
    )
    return {"fused": merged, "images_raw": extract_images(merge_candidates(web_candidates))}
