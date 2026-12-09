"""飞书导入 worker（M3 批次 3 / B20 B 线——api.md §4.7~4.9；data-model §1.17）。

图外组件（ADR-011 v1.76 增注）：不进图拓扑、不产生 SSE 事件；进程内队列 + 串行
worker（自用单人——data-model §1.17 索引注），按文档单元逐个推进、可中断可恢复
（cursor 断点游标）。重启经启动钩子重入队 `status IN (pending,running)` 未完成
任务行（§1.17 :534 / §4 :608——消费端见 FeishuImportWorker.start，G5）。

**同步覆盖面（多空间，2026-11-30 用户裁决）**：单任务多空间（D1——一次触发=
一行 kb_import_jobs，REST §4.7/§4.9/409007 per-user/前端聚合面零变化）——
`resolve_spaces` 全量返回全部可读空间（FEISHU_SPACE_ID **停止消费**，D4——
settings 字段保留+弃用注）；manual 触发=全部可读空间；scheduled 触发=可读空间
∩ 用户本地飞书行 distinct space_ids（新空间首导走手动，判定/执行两侧显式设门，
D3）。执行为**两阶段**（D2）：先全量 walk 作用域内全部空间 + 出各空间 plan
（total_docs 触发时快照一次写定，不随执行跳增——api.md §4.9「按触发时快照
计数」），再逐空间执行。

**cursor 形态（D5，零 DDL）**：`{"spaces":{space_id:processed_index},
"done_spaces":[space_id...], "walk_errors_registered":[space_id...]}`——
per-space 断点游标；legacy 平铺形状 `{space_id, processed_index}` 读取时显式映射
迁移（`_migrate_cursor`，不抛、保进度）；空间删除段完成后置 done_spaces（续跑
跳过 walk/判定/删除，防整文件重拉）；「walk errors 仅首趟登记」用显式标记
（不能以游标 0 推断——零单元空间每次续跑会重复登记）。

**stats.spaces（D10）**：`stats.spaces=[{space_id,name,total,imported,failed,
skipped,deleted,local_rows?}...]` JSONB 附加键（REST §4.9 不投影 stats——零
REST 面）；per-space 计数分解 + 每空间结束 transition 落列（防续跑丢计数）；
终态 transition 补写 failures（最后空间的条目不静默丢失）。

**同步 diff 判定序**（api.md §4.7，2026-11-25 C4=(a)——对远端树上每个文档单元依次
判定，命中即止）：
① 本地无该 node_token → 新增，重导；
② 本地 catalog_path 全串（祖先+自身标题，data-model §1.18「含自身标题」条）与远端
   不同 → 移动/改名，该节点及其子树全部重导（子树全链物化随父变——比对基准=
   kb_documents.catalog_path 列，零新存储；轻审 P1-2 钉正：仅祖先链比对改标题不命中）；
③ 远端 obj_edit_time 大于本地记录值 → 变更，重导；
④ 远端 obj_edit_time 缺失或为 0 → 启用 content_hash 兜底：重拉内容、与
   kb_documents.content_hash 比对，不同才重导；
⑤ 其余 → 未变更，跳过，不计入 total_docs。
「重导」= 整文档单元替换（§4.5 同款三存储级联后重建）。远端删除（C5=(a) 用户授权）：
同步 diff 差集（远端已不存在的本地 node_token）→ 对应 kb_documents 走 §4.5 同款
三存储级联删除，删除计数入 stats.deleted_docs（不进五数）。

字面面（api.md §4.9 钉注，⑦/C8/G13）：mindnote/slides 每文档单元 skipped+1 且
failures 条目 message「<obj_type> 无读取 API，已跳过」；sheet/bitable message
「本期未实装读取通道」（指 wiki 文档单元级读取；docx 内嵌 sheet(30) 块经
**v1.20 契约批回填段**承接——装配后、切分前同步读 sheets API：placeholder 翻
false + meta.rows/col_count 物化，失败保留占位不算文档失败、超限截断计数留痕
parse_meta.feishu.sheet_backfill + degraded_blocks["sheet_backfill_truncated"]，
重入队幂等——placeholder=false 节点跳过；bitable(18) 走 Base API 域、本批零回填）；
shortcut 节点不计文档单元、不进五数；failure_summary 由
failures 数组按 category 派生（首见序）、不落存储列（G4）；附件类型与大小同上传
白名单（pdf/md/txt/docx + 20MB——读 kb_settings 与上传同源），超限/白名单外进失败
清单 category=attachment_unsupported；imported_docs 计数时点=文档行建成进流水线
即计（G10，其后归一化/索引失败算文档 failed 不回写任务）。

obj_edit_time 行为已实证（2026-11-29 M4 批次 0 三臂摘牌）：移动/改名不 bump
obj_edit_time → 判定序②兜住；内容变更 bump → ③防线成立；无漏检窗口（ARCHITECTURE
R26）。

事务纪律：worker 为短事务例外口径（同 KbDocumentRepository）——每步独立 session
一次 commit；REST 建行侧（import_service）只 flush 不 commit（事务边界在 get_db）。
凭据纪律：凭据只经 feishu_client/settings 单例读取，零打印零回显。
"""

import asyncio
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, update

from app.core.config import kb_settings
from app.core.logger import BusinessLog
from app.db.models import KbDocument, KbImportJob, Source
from app.db.session import get_session_factory
from app.rag.feishu_client import (
    FeishuAttachmentTooLargeError,
    FeishuClient,
    FeishuClientError,
    SheetValuesData,
    get_default_feishu_client,
)
from app.rag.feishu_mapper import (
    PARSER_FEISHU_BLOCKS,
    FeishuMappingResult,
    build_document_node,
    build_feishu_parse_meta,
    map_blocks,
)
from app.rag.ir_schema import DOC_KINDS, IrNode, IrNodeType
from app.rag.pipeline import KbPipeline, _default_spec_payload, get_kb_pipeline
from app.rag.service import MinioPrefixPurger
from app.rag.storage import get_kb_minio_client, put_ir_json
from app.rag.tree_assembler import assemble_catalog_tree, attach_block_tree

# ---------------------------------------------------------------------------
# 常量（代码常量——不入 Nacos，data-model §1.17 注「令牌桶参数为代码常量」）
# ---------------------------------------------------------------------------

#: 5 QPS 令牌桶（api.md §4.7 钉注「5 QPS 令牌桶节流」）
IMPORT_QPS = 5
IMPORT_MIN_INTERVAL_S = 1.0 / IMPORT_QPS  # 0.2s

#: 失败分类（api.md §4.9 category 非封闭枚举——值域随实现批钉；state errors[] 先例）
CATEGORY_UNSUPPORTED_TYPE = "unsupported_type"
CATEGORY_BLOCK_FETCH_FAILED = "block_fetch_failed"
CATEGORY_ATTACHMENT_DOWNLOAD_FAILED = "attachment_download_failed"
CATEGORY_ATTACHMENT_UNSUPPORTED = "attachment_unsupported"
CATEGORY_NORMALIZE_FAILED = "normalize_failed"
CATEGORY_INDEX_FAILED = "index_failed"
CATEGORY_PERMISSION_DENIED = "permission_denied"
#: 空间级失败（多空间 D7——新 category，非封闭枚举；不用 permission_denied 误导：
#: 零节点+errors 与子树失败同形，root_error 显式化后整空间失败单独留痕）
CATEGORY_SPACE_WALK_FAILED = "space_walk_failed"

#: 瞬态失败分类（worker 内有界重试；其余分类确定性失败不重试——重试只救抖动不救裁决）
TRANSIENT_CATEGORIES: frozenset[str] = frozenset(
    {CATEGORY_BLOCK_FETCH_FAILED, CATEGORY_ATTACHMENT_DOWNLOAD_FAILED}
)
#: 单单元最大尝试次数（1 首试 + 2 重试）
UNIT_MAX_ATTEMPTS = 3

#: 可读取的文档单元类型（SDK 直读 docx + file 附件；wiki obj_type 其余值不可读）
READABLE_OBJ_TYPES: frozenset[str] = frozenset({"docx", "file"})
#: 本期未实装读取通道（C8=(a)——message 与「无读取 API」区分）
NOT_IMPLEMENTED_READ_TYPES: frozenset[str] = frozenset({"sheet", "bitable"})

#: kb_import_jobs 四态终态（重入队不入列）
_JOB_TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "failed"})
#: 重入队状态集（§1.17 :534 / §4 :608——pending=已建未启动也须恢复）
JOB_REQUEUE_STATUSES: tuple[str, ...] = ("pending", "running")

#: 五数零值（建行初始形态——恒等式 processed=imported+failed+skipped）
FIVE_ZERO_PROGRESS: dict[str, int] = {
    "total_docs": 0,
    "processed_docs": 0,
    "imported_docs": 0,
    "failed_docs": 0,
    "skipped_docs": 0,
}

#: dict 缺席哨兵（scheduled per-space walk 缓存——None 已被用作「门挡」语义，
#: 须与「未 walk」区分）
_UNSET = object()


# ---------------------------------------------------------------------------
# 判定序数据形态（纯函数面——test_kb_import_worker 直接消费）
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RemoteUnit:
    """远端文档单元（树物化目录链 + 变更判据；树 BFS 序）。"""

    node_token: str
    obj_token: str
    obj_type: str
    title: str
    obj_edit_time: int | None
    catalog_ids: list[str]
    catalog_path: list[str]  # 含自身标题（C9=(a)）
    is_shortcut: bool = False


@dataclass(slots=True)
class LocalDoc:
    """本地比对基准（kb_documents 行投影——判定序②③④的比对原料）。

    `space_id`：parse_meta.feishu.space_id（**per-space 比对/差集的作用域键**——
    本地行按目标空间过滤后进判定序，他空间行不进比对也不进差集；多空间下每空间
    只对自己的本地行负责，跨空间永不误删）；`title`：审计留痕面（级联删除逐文档
    日志）。"""

    document_id: str
    node_token: str
    obj_edit_time: int | None
    catalog_path: str | None  # 列原文（「/」连接串）
    content_hash: str | None
    space_id: str = ""
    title: str | None = None


@dataclass(slots=True)
class PlanUnit:
    """计划单元：远端单元 + 动作（import=重导；skip_trace=不可读类型跳过留痕）。"""

    remote: RemoteUnit
    action: str


@dataclass(slots=True)
class SyncPlan:
    """同步计划：units（待处理单元，五数 total_docs 基准）+ deletions（差集）。"""

    units: list[PlanUnit] = field(default_factory=list)
    deletions: list[LocalDoc] = field(default_factory=list)

    @property
    def meaningful(self) -> bool:
        """建行判据（G7）：有重导或差集非空（仅 skip_trace 不算变更）。"""
        return any(u.action == "import" for u in self.units) or bool(self.deletions)


@dataclass(slots=True)
class _SpacePlan:
    """单空间计划（两阶段 phase-1 产物——D2/D9）：plan/units/local_by_token/
    tokens/obj_map 全部 per-space 局部状态（结构隔离——跨空间零共享，deferred
    精判同源比对前提）；`failed`=空间级失败（D7 root_error/连接层——零导入零
    删除）；`walk_incomplete`=per-space 删除门原料（D6）。"""

    space_id: str
    name: str
    plan: SyncPlan
    units: list[RemoteUnit]
    local_by_token: dict[str, LocalDoc]
    tokens: frozenset[str]
    obj_map: dict[str, str]
    walk_incomplete: bool
    failed: bool = False


def catalog_path_string(path: list[str]) -> str:
    """目录链标题串（data-model §1.7 catalog_path 列：「/」连接）。"""
    return "/".join(path)


# ---------------------------------------------------------------------------
# 多空间 cursor（D5 零 DDL——形态演进 + legacy 平铺形状读取时映射迁移）
# ---------------------------------------------------------------------------

#: cursor 附加键：walk errors 已登记空间（「仅首趟登记」显式标记——D5；不能以
#: 游标 0 推断，零单元空间每次续跑会重复登记）
_CURSOR_REGISTERED_KEY = "walk_errors_registered"
#: 判定序④收集哨兵（计划期零拉取——④ 命中单元先入计划、精判后裁决）
_DEFERRED_STEP4_SENTINEL = "<deferred-step4>"


def _new_cursor() -> dict[str, Any]:
    """新形态 cursor（多空间 D5）：per-space 游标 map + done 空间表 + 登记标记表。"""
    return {"spaces": {}, "done_spaces": [], _CURSOR_REGISTERED_KEY: []}


def _migrate_cursor(raw: dict[str, Any] | None) -> dict[str, Any]:
    """cursor 演进迁移（D5，零 DDL）：legacy 平铺形状 `{space_id, processed_index}`
    读取时显式映射为新形状 `{spaces:{space_id:processed_index}, done_spaces:[...]}`——
    不抛、保住该空间进度；新形状原样归一（键缺失补空表）。"""
    cursor = _new_cursor()
    if not raw:
        return cursor
    if isinstance(raw.get("spaces"), dict):
        cursor["spaces"] = {str(k): int(v) for k, v in raw["spaces"].items()}
    else:
        legacy_space = str(raw.get("space_id") or "")
        if legacy_space:
            cursor["spaces"][legacy_space] = int(raw.get("processed_index") or 0)
    cursor["done_spaces"] = [str(s) for s in (raw.get("done_spaces") or [])]
    cursor[_CURSOR_REGISTERED_KEY] = [str(s) for s in (raw.get(_CURSOR_REGISTERED_KEY) or [])]
    return cursor


def _merge_space_stats(existing: Any, entry: dict[str, Any]) -> list[dict[str, Any]]:
    """stats.spaces 条目合并（D10）：按 space_id 以新覆旧，既有条目保序在前、
    新条目追加在后（续跑只更新当次空间条目，其余空间条目原样保留）。"""
    merged: list[dict[str, Any]] = []
    replaced = False
    for item in existing or []:
        if isinstance(item, dict) and str(item.get("space_id") or "") == entry["space_id"]:
            merged.append(dict(entry))
            replaced = True
        elif isinstance(item, dict):
            merged.append(dict(item))
    if not replaced:
        merged.append(dict(entry))
    return merged


def _space_walk_failed_entry(space_name: str, code: str) -> dict[str, Any]:
    """空间级失败条目（D7——四键形状零变化；空间上下文在 title 与日志，
    space_id 属内部标识不进条目）。"""
    return {
        "title": f"知识空间 {space_name or '未知'}",
        "category": CATEGORY_SPACE_WALK_FAILED,
        "message": f"空间遍历失败，已跳过（{code or 'code 未知'}）",
        "document_id": None,
    }


def judge_unit_action(
    remote: RemoteUnit,
    local: LocalDoc | None,
    *,
    pull_content_hash: Callable[[RemoteUnit], str],
) -> str:
    """同步 diff 判定序（api.md §4.7 五步命中即止）——返回 "import" | "unchanged"。

    ①本地无 node_token → import；②catalog_path 全串不同 → import（移动/改名）；
    ③远端 obj_edit_time > 本地记录 → import；④远端 obj_edit_time 缺失/0 →
    content_hash 兜底（不同才 import）；⑤其余 → unchanged。④ 仅在 ③ 不可判
    （缺失/0）时可达；②③ 命中即止不触达重拉（B5 反例锚点）。

    ③④ 行为已实证（2026-11-29 M4 批次 0 三臂摘牌，V10 三动作矩阵「待真库实测
    复核」摘牌）：移动/改名不 bump obj_edit_time → ② 兜住；内容变更 bump → ③
    防线成立；无漏检窗口（ARCHITECTURE R26）。
    """
    if local is None:  # ① 新增
        return "import"
    if (local.catalog_path or "") != catalog_path_string(remote.catalog_path):  # ② 移动/改名
        return "import"
    remote_edit = remote.obj_edit_time
    if remote_edit:  # ③ 正反例各一（行为已实证 2026-11-29 M4 批次 0 三臂摘牌——
        # ARCHITECTURE R26）；B5 反例锚点：edit_time 正常零重拉
        return "import" if remote_edit > (local.obj_edit_time or 0) else "unchanged"
    pulled = pull_content_hash(remote)  # ④ content_hash 兜底
    return "import" if pulled != (local.content_hash or "") else "unchanged"


def compute_sync_plan(
    units: list[RemoteUnit],
    local_by_token: dict[str, LocalDoc],
    *,
    content_hash_fn: Callable[[RemoteUnit], str] | None,
) -> SyncPlan:
    """同步计划：逐单元判定（shortcut 不计文档单元不进五数——G13）+ 差集。

    - 不可读类型（mindnote/slides/sheet/bitable 等）恒 skip_trace 留痕（每同步
      一条 failures——api.md §4.9 字面面），不进判定序；
    - content_hash_fn=None（定时判定侧）：④ 单元保守视为候选（不重拉内容，建行
      交执行期精确判定）——判定侧零内容拉取；
    - deletions = 本地有而远端无（差集，C5=(a)）。
    """
    plan_units: list[PlanUnit] = []
    remote_tokens: set[str] = set()
    for unit in units:
        if unit.is_shortcut:
            continue  # G13：引用边非文档单元
        remote_tokens.add(unit.node_token)
        if unit.obj_type not in READABLE_OBJ_TYPES:
            plan_units.append(PlanUnit(remote=unit, action="skip_trace"))
            continue
        local = local_by_token.get(unit.node_token)
        pull: Callable[[RemoteUnit], str] = (
            content_hash_fn or (lambda u: "<scheduled-conservative>")
        )
        if judge_unit_action(unit, local, pull_content_hash=pull) == "import":
            plan_units.append(PlanUnit(remote=unit, action="import"))
    deletions = [
        doc for token, doc in local_by_token.items() if token not in remote_tokens
    ]
    return SyncPlan(units=plan_units, deletions=deletions)


def derive_failure_summary(failures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """failure_summary 由 failures 按 category 计数派生（G4：不落存储列）。

    首见序排列；skip 类（unsupported_type）条目同样计入——与 skipped_docs 正交
    （前者=条目数按分类、后者=文档数）。
    """
    counts: dict[str, int] = {}
    for entry in failures:
        category = str(entry.get("category", ""))
        counts[category] = counts.get(category, 0) + 1
    return [{"category": category, "count": count} for category, count in counts.items()]


# ---------------------------------------------------------------------------
# sheet(30) 装配后回填段（data-model §1.18 v1.20 30 行——树装配后、切分前）
# ---------------------------------------------------------------------------

#: 回填超限降级在 parse_meta.feishu.degraded_blocks 的留痕键（升格本身非降级不计入
#: ——此处计的是回填护栏截断造成的内容缺失，契约 0 值省略键同款纪律）
SHEET_BACKFILL_TRUNCATED_KEY = "sheet_backfill_truncated"


@dataclass(slots=True)
class SheetBackfillReport:
    """sheet(30) 回填段产物（parse_meta.feishu 留痕原料——§1.18 v1.20 30 行）。"""

    backfilled: int = 0
    failed: int = 0
    failed_categories: dict[str, int] = field(default_factory=dict)
    truncated_nodes: int = 0
    truncated_rows: int = 0
    truncated_cols: int = 0
    truncated_cells: int = 0

    def parse_meta_block(self) -> dict[str, Any]:
        """parse_meta.feishu.sheet_backfill（0 值省略键；全零 → 空 dict → 调用方省略整键；
        存储侧附加不进 REST 投影——沿 parse_meta 附加键登记判例）。"""
        block: dict[str, Any] = {}
        if self.truncated_rows:
            block["truncated_rows"] = self.truncated_rows
        if self.truncated_cols:
            block["truncated_cols"] = self.truncated_cols
        if self.truncated_cells:
            block["truncated_cells"] = self.truncated_cells
        if self.failed:
            block["failed"] = self.failed
        if self.failed_categories:
            block["failed_categories"] = dict(self.failed_categories)
        return block

    def degraded_delta(self) -> dict[str, int]:
        """并入 parse_meta.feishu.degraded_blocks 的增量（超限降级留痕——空 = 零超限）。"""
        if self.truncated_nodes:
            return {SHEET_BACKFILL_TRUNCATED_KEY: self.truncated_nodes}
        return {}


def _iter_ir_nodes(node: IrNode) -> Any:
    """整树先序遍历（document 根 + children 递归；无兄弟指针——ir_schema 序）。"""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


async def backfill_sheet_placeholders(
    root: IrNode,
    fetch: Callable[[str], Awaitable[SheetValuesData]],
) -> SheetBackfillReport:
    """扫描占位升格表 → sheets 值矩阵回填（§1.18 v1.20 30 行：装配后、切分前同步读）。

    - 扫描面：type=table + meta.placeholder is True + meta.sheet_token 非空（bitable(18)
      占位走 Base API 域、非 sheets 通道——本批零回填，token 留痕即终点；image(27)
      素材占位归素材下载通道）；
    - 成功：meta.rows（物化矩阵，含表头首行）/ meta.col_count 物化 + placeholder 翻 false
      （`[sheet]` 占位字面恒保留——纯文本消费面兜底）；
    - 失败（FeishuClientError 族，含分类 FeishuSheetValuesError）：占位保留、不算文档
      失败（27 行 image 先例同款），failed/failed_categories 计数留痕；
    - 重入队幂等：placeholder 已非 true 的节点跳过——同一任务重跑不重复拉取、
      不重复写、不重复计数。
    """
    report = SheetBackfillReport()
    for node in _iter_ir_nodes(root):
        if node.type is not IrNodeType.TABLE:
            continue
        meta = node.meta
        if meta.get("placeholder") is not True:
            continue  # 非占位表（含已回填 placeholder=false）——幂等跳过
        token = str(meta.get("sheet_token") or "")
        if not token:
            continue  # bitable(18) 等：非 sheets 通道占位，本批零回填
        try:
            data = await fetch(token)
        except FeishuClientError as exc:
            category = str(getattr(exc, "category", "") or "connection")
            report.failed += 1
            report.failed_categories[category] = report.failed_categories.get(category, 0) + 1
            continue  # 保留占位、不算文档失败
        except Exception as exc:  # noqa: BLE001 —— 契约「回填失败保留占位、不算文档
            # 失败」无条件成立（评审 P3：意外异常若逃逸会经单元兜底整文档归
            # normalize_failed，且 loguru opt(exception) 全栈落 error 日志——栈含
            # 正文片段违反零 payload 纪律）。留痕只记类型名，零消息内容。
            category = f"unexpected:{type(exc).__name__}"
            report.failed += 1
            report.failed_categories[category] = report.failed_categories.get(category, 0) + 1
            continue  # 保留占位、不算文档失败
        meta["placeholder"] = False
        meta["rows"] = data.rows
        meta["col_count"] = max((len(row) for row in data.rows), default=0)
        report.backfilled += 1
        if data.truncated_rows or data.truncated_cols or data.truncated_cells:
            report.truncated_nodes += 1
        report.truncated_rows += int(data.truncated_rows)
        report.truncated_cols += int(data.truncated_cols)
        report.truncated_cells += int(data.truncated_cells)
    return report


# ---------------------------------------------------------------------------
# 令牌桶（5 QPS——代码常量；clock/sleep 注入缝供测试零等待）
# ---------------------------------------------------------------------------


class TokenBucket:
    """最小间隔节流（5 QPS → 200ms；api.md §4.7 钉注）——串行 worker 单消费者。"""

    def __init__(
        self,
        *,
        min_interval_s: float = IMPORT_MIN_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._min_interval_s = min_interval_s
        self._clock = clock
        self._sleep = sleep
        self._last_ts: float | None = None

    async def acquire(self) -> None:
        now = self._clock()
        if self._last_ts is not None:
            wait = self._min_interval_s - (now - self._last_ts)
            if wait > 0:
                await self._sleep(wait)
                now = self._clock()
        self._last_ts = now


async def resolve_spaces(client: Any) -> list[Any]:
    """目标知识空间裁决（多空间遍历——2026-11-30 用户裁决，D4）：
    `list_spaces()` 全量返回（全部可读空间都进同步作用域，多空间不再显式拒绝）；
    空列表仍拒 FeishuClientError「无可用知识空间」。

    FEISHU_SPACE_ID **停止消费**（settings 字段保留+弃用注——.env 用户侧零破坏）：
    绑定已设仍全空间遍历（RT-4 弃用回归锁）。整任务 failed 仅限本函数/底层
    list_spaces 整体失败（D7 终态语义——现状同款）。"""
    spaces = await client.list_spaces()
    if not spaces:
        raise FeishuClientError("无可用知识空间（应用未加为知识库成员或未开通只读权限）")
    return spaces


def _walk_nodes_to_units(walk_result: Any) -> list[RemoteUnit]:
    """walk 节点平铺 → 树装配物化目录链 → RemoteUnit 列表（树 BFS 序）。

    catalog_ids/catalog_path 由 assemble_catalog_tree 沿树物化（§1.18 C9=(a)：
    catalog_path 含自身标题、顶层=[自身标题]）；shortcut 经 meta.node_type 透传
    （装配器防御④同口径）；obj_edit_time 走 meta.obj_edit_time 契约键。
    """
    ir_nodes: list[IrNode] = []
    obj_token_by_token: dict[str, str] = {}
    for info in walk_result.nodes:
        meta: dict[str, Any] = {
            "raw_type": info.obj_type,  # 双层 type：obj_type 原值全量留痕（§1.8#4）
            "obj_edit_time": info.obj_edit_time,
        }
        if info.node_type:
            meta["node_type"] = info.node_type  # shortcut 透传（tree_assembler 防御④）
        ir_nodes.append(
            IrNode(
                id=f"fs:node:{info.node_token}",
                parent_id=f"fs:node:{info.parent_node_token}" if info.parent_node_token else None,
                type="document",  # type: ignore[arg-type]
                title=info.title or None,
                doc_kind=info.obj_type if info.obj_type in DOC_KINDS else None,
                meta=meta,
            )
        )
        obj_token_by_token[info.node_token] = info.obj_token

    root, _report = assemble_catalog_tree(ir_nodes)
    units: list[RemoteUnit] = []
    queue: deque[IrNode] = deque(root.children)
    while queue:
        node = queue.popleft()
        token = node.id.removeprefix("fs:node:")
        units.append(
            RemoteUnit(
                node_token=token,
                obj_token=obj_token_by_token.get(token, ""),
                obj_type=str(node.meta.get("raw_type", "")),
                title=node.title or "",
                obj_edit_time=edit_time_of(node),
                catalog_ids=list(node.catalog_ids),
                catalog_path=list(node.catalog_path),
                is_shortcut=node.meta.get("node_type") == "shortcut",
            )
        )
        queue.extend(node.children)
    return units


def edit_time_of(node: IrNode) -> int | None:
    """meta.obj_edit_time 读取（int | 数字串 | None 归一——SDK 字段形态防御）。"""
    value = node.meta.get("obj_edit_time")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _skip_trace_entry(unit: RemoteUnit) -> dict[str, Any]:
    """不可读类型 failures 条目（api.md §4.9 字面面——⑦/C8 两 message 区分）。"""
    if unit.obj_type in NOT_IMPLEMENTED_READ_TYPES:
        message = "本期未实装读取通道"
    else:
        message = f"{unit.obj_type} 无读取 API，已跳过"
    return {
        "title": unit.title or unit.node_token,
        "category": CATEGORY_UNSUPPORTED_TYPE,
        "message": message,
        "document_id": None,
    }


def _failure_entry(unit: RemoteUnit, category: str, message: str) -> dict[str, Any]:
    """失败清单条目（四键；document_id=null=文档未建成——api.md §4.9）。"""
    return {
        "title": unit.title or unit.node_token,
        "category": category,
        "message": message,
        "document_id": None,
    }


def _error_code_of(err: Any) -> str:
    """错误码提取（walk 错误串归一化面——`code=NNNNN` 形态；无码空串）。"""
    import re as _re

    match = _re.search(r"code=(\d+)", str(err))
    return f"code={match.group(1)}" if match else "code 未知"


# ---------------------------------------------------------------------------
# 仓储（短事务自管 session——图外 worker 例外口径，同 KbDocumentRepository）
# ---------------------------------------------------------------------------


class KbImportJobRepository:
    """kb_import_jobs 数据访问（worker/定时侧——乐观状态卫同六态流水线口径）。"""

    async def load(self, job_id: str) -> dict[str, Any] | None:
        """全列投影（worker 消费面：status/cursor/progress/failures/stats/user_id）。"""
        async with get_session_factory()() as session:
            row = await session.get(KbImportJob, _as_uuid(job_id))
            if row is None:
                return None
            return {
                "id": row.id,
                "user_id": row.user_id,
                "connector": row.connector,
                "trigger": row.trigger,
                "status": row.status,
                "cursor": row.cursor,
                "progress": row.progress,
                "failures": row.failures,
                "stats": row.stats,
                "started_at": row.started_at,
                "finished_at": row.finished_at,
            }

    async def transition(
        self,
        job_id: str,
        *,
        expect: set[str],
        to: str,
        fields: dict[str, Any],
    ) -> bool:
        """乐观状态迁移（expect 状态集卫；rowcount 0=并发改写/行删 → abort）。"""
        stmt = (
            update(KbImportJob)
            .where(KbImportJob.id == _as_uuid(job_id), KbImportJob.status.in_(expect))
            .values(**fields, status=to)
        )
        async with get_session_factory()() as session:
            result = await session.execute(stmt)
            await session.commit()
            return (getattr(result, "rowcount", 0) or 0) > 0

    async def list_requeue_ids(self) -> list[str]:
        """启动钩子登记行 → 重入队 id 列表（status IN (pending,running)——§1.17）。"""
        async with get_session_factory()() as session:
            result = await session.scalars(
                select(KbImportJob.id).where(KbImportJob.status.in_(JOB_REQUEUE_STATUSES))
            )
            return [str(value) for value in result.all()]

    async def has_active(self) -> bool:
        """全局进行中任务存在（定时触发门——G7：撞进行中不建行）。"""
        async with get_session_factory()() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(KbImportJob)
                .where(KbImportJob.status.in_(JOB_REQUEUE_STATUSES))
            )
            return bool(int(count or 0))

    async def create_job(
        self,
        *,
        user_id: str,
        trigger: str,
        progress: dict[str, int],
        stats: dict[str, Any] | None = None,
    ) -> str:
        """建行（定时侧短事务；REST 建行走 import_service 请求级 session）。"""
        job_id = uuid.uuid4()
        async with get_session_factory()() as session:
            session.add(
                KbImportJob(
                    id=job_id,
                    user_id=uuid.UUID(user_id),
                    connector="feishu",
                    trigger=trigger,
                    status="pending",
                    cursor=None,
                    progress=dict(progress),
                    failures=[],
                    stats=stats,
                )
            )
            await session.commit()
        return str(job_id)


class FeishuImportDocRepository:
    """kb_documents worker 面数据访问（本地比对行 / 建行 / 级联删 pg 腿）。"""

    async def list_local_rows(self, user_id: str, *, space_id: str = "") -> list[LocalDoc]:
        """飞书来源本地行（parse_meta.feishu 四键承载 node_token/obj_edit_time）。

        `space_id` 过滤（评审 P1）：只取 parse_meta.feishu.space_id 与目标空间一致
        的行——他空间行不进判定序比对也不进差集（空间绑定错配不触发跨空间全删）；
        space_id 为空串时不过滤（防御形态，生产路径恒传解析后的目标空间）。

        附件行的 feishu 键由流水线 normalizing 段合并保留（见 pipeline._run_normalizing
        ——parse_meta 不得被归一化产物覆写丢失，否则同步 diff 恒判「新增」重复建行）。
        """
        uid = _as_uuid(user_id)
        feishu_col = KbDocument.parse_meta["feishu"]
        filters = [KbDocument.user_id == uid, feishu_col.is_not(None)]
        if space_id:
            filters.append(feishu_col["space_id"].astext == space_id)
        async with get_session_factory()() as session:
            rows = (await session.scalars(select(KbDocument).where(*filters))).all()
            local: list[LocalDoc] = []
            for row in rows:
                feishu = (row.parse_meta or {}).get("feishu") or {}
                token = str(feishu.get("node_token") or "")
                if not token:
                    continue
                edit = feishu.get("obj_edit_time")
                local.append(
                    LocalDoc(
                        document_id=str(row.id),
                        node_token=token,
                        obj_edit_time=int(edit) if isinstance(edit, (int, float)) else None,
                        catalog_path=row.catalog_path,
                        content_hash=row.content_hash,
                        space_id=str(feishu.get("space_id") or ""),
                        title=row.title,
                    )
                )
            return local

    async def list_feishu_user_ids(self) -> list[str]:
        """定时 diff 服务对象：已有飞书来源文档的用户（存量导入用户）。"""
        async with get_session_factory()() as session:
            result = await session.scalars(
                select(KbDocument.user_id)
                .where(KbDocument.parse_meta["feishu"].is_not(None))
                .distinct()
            )
            return [str(value) for value in result.all()]

    async def list_local_space_ids(self, user_id: str) -> list[str]:
        """用户飞书来源本地行的 distinct space_id（多空间 D3/D8 原料）——
        scheduled 作用域=可读空间 ∩ 本集（首导门判定基准）；不在可读集内的成员
        即「远端消失空间」。参数绑定走 SQLAlchemy 表达式（零拼接）。"""
        uid = _as_uuid(user_id)
        feishu_col = KbDocument.parse_meta["feishu"]
        space_col = feishu_col["space_id"].astext
        async with get_session_factory()() as session:
            result = await session.scalars(
                select(space_col)
                .where(
                    KbDocument.user_id == uid,
                    feishu_col.is_not(None),
                    space_col.is_not(None),
                )
                .distinct()
            )
            return [str(value) for value in result.all() if value]

    async def create(self, fields: dict[str, Any]) -> str:
        """建行（worker 短事务——commit 后行对流水线/启动钩子可见）。"""
        row = KbDocument(**fields)
        async with get_session_factory()() as session:
            session.add(row)
            await session.commit()
        return str(row.id)

    async def delete_cascade(self, document_id: str, *, user_id: str) -> None:
        """pg 腿删除：行删（kb_chunks 经 FK CASCADE）+ sources 反向引用清理
        （§4.5 同款——零 REFERENCES 手工维护）。

        评审 P3 纵深防御：DELETE/UPDATE 均带 user_id 卫（与 §4.5 手动删除
        _load_owned 双条件同口径——现路径 doc id 已源自 user 隔离查询，本卫为
        第二道腿）。"""
        doc_uuid = _as_uuid(document_id)
        uid = _as_uuid(user_id)
        async with get_session_factory()() as session:
            await session.execute(
                delete(KbDocument).where(KbDocument.id == doc_uuid, KbDocument.user_id == uid)
            )
            await session.execute(
                update(Source)
                .where(Source.kb_doc_id == doc_uuid, Source.user_id == uid)
                .values(kb_doc_id=None, kb_chunk_ids=None)
            )
            await session.commit()

    async def exists(self, document_id: str) -> bool:
        """行存在性（级联幂等判据——行已删（并发/上次续跑已级联）→ False）。"""
        async with get_session_factory()() as session:
            found = await session.scalar(
                select(KbDocument.id).where(KbDocument.id == _as_uuid(document_id))
            )
            return found is not None

    async def update_feishu_parse_meta_block(
        self, document_id: str, key: str, block: dict[str, Any]
    ) -> None:
        """回填 `parse_meta.feishu.<key>` 可选块（KB 图片管线批 2：`image_backfill`）。

        `key` 全部为代码常量（零用户输入，无 jsonb 路径注入面）；读-改-写在 worker
        串行消费下无并发面（流水线在 `_ingest_docx` 返回后才入队，本方法先于入队）。
        """
        async with get_session_factory()() as session:
            row = await session.get(KbDocument, _as_uuid(document_id))
            if row is None:
                return
            parse_meta = dict(row.parse_meta or {})
            feishu = dict(parse_meta.get("feishu") or {})
            feishu[key] = block
            parse_meta["feishu"] = feishu
            row.parse_meta = parse_meta
            await session.commit()


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


# ---------------------------------------------------------------------------
# worker
# ---------------------------------------------------------------------------


class FeishuImportWorker:
    """飞书导入 worker：进程内队列 + 串行消费（图外组件，ADR-011）。

    依赖全注入（jobs/docs 仓储、client 工厂、入库流水线、spec 快照供给、MinIO
    工厂、级联清理协作者）——单测注入假体零网络零 DB；生产经 `get_import_worker`
    装配。`es_indexer` 为删除级联 ES 腿（B18 实装——生产注入 get_kb_es_indexer()，
    注入 None 时零操作=灰度安全兜底）。
    """

    def __init__(
        self,
        *,
        jobs: KbImportJobRepository,
        docs: FeishuImportDocRepository,
        client_provider: Callable[[], FeishuClient],
        pipeline: KbPipeline,
        spec_payload_provider: Callable[[], dict[str, Any]],
        minio_client: Callable[[], Any],
        purger: Any | None = None,
        es_indexer: Any | None = None,
        bucket: TokenBucket | None = None,
    ) -> None:
        self._jobs = jobs
        self._docs = docs
        self._client_provider = client_provider
        self._pipeline = pipeline
        self._spec_payload_provider = spec_payload_provider
        self._minio_factory = minio_client
        self._purger = purger if purger is not None else MinioPrefixPurger()
        self._es_indexer = es_indexer
        self._bucket = bucket or TokenBucket()
        # 判定序④收集器不落实例字段（D9 结构消除）：per-space 局部列表——实例
        # 字段会在连续空间间串状态（跨空间 mention 同源比对前提被破坏）。
        self._task: asyncio.Task[None] | None = None
        self._queue: asyncio.Queue[str] | None = None

    # ---- 队列面 ----

    @property
    def queue(self) -> asyncio.Queue[str]:
        if self._queue is None:
            self._queue = asyncio.Queue()
        return self._queue

    def enqueue(self, job_id: str) -> None:
        """登记任务（REST BackgroundTasks / 定时任务 / 启动钩子重入队同缝）。"""
        self.queue.put_nowait(str(job_id))

    async def start(self) -> None:
        """启动：消费启动钩子登记行（status IN (pending,running)）+ spawn worker。

        data-model §1.17 :534 / §4 :608：进程内队列无持久化、重启即失——启动时
        重入队未完成任务行续跑（断点游标续跑；pending=已建未启动也须恢复）。
        这是 B20 验收断言「重启后 pending/running 任务行被 worker 实际续跑重入队」
        的消费端（G5）。
        """
        for job_id in await self._jobs.list_requeue_ids():
            self.enqueue(job_id)
        if self._task is None:
            self._task = asyncio.create_task(self._worker_loop(), name="kb-import-worker")

    async def stop(self) -> None:
        """停机：取消 worker（队列内残留由下次启动重入队承接——队列无持久化）。"""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _worker_loop(self) -> None:
        while True:
            job_id = await self.queue.get()
            try:
                await self.process_job(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 —— 单任务失败不拖垮消费循环
                BusinessLog(
                    message=f"kb 导入 worker 处理异常（{type(exc).__name__}，单任务失败已隔离）",
                    action="kb_import_worker",
                    entity="kb_import_job",
                    entity_id=job_id,
                ).error(exc)
            finally:
                self.queue.task_done()

    # ---- 任务推进 ----

    async def process_job(self, job_id: str) -> str:
        """推进单任务至终态；返回终态语义：completed|failed|gone|aborted。

        多空间两阶段（D1/D2）：一次触发=一行任务，作用域内全部空间先全量 walk
        出各空间 plan（total_docs 触发时快照一次写定），再逐空间执行。断点游标
        （cursor.spaces[space_id]）续跑：per-space units 段按游标跳过已推进段；
        done_spaces 内空间续跑整体跳过（walk/判定/删除——防整文件重拉，D5）；
        deletions 段幂等（行已删时级联为 no-op）。进度五数跨空间聚合、自游标
        续算。空间级失败（root_error/连接层）进 failures 不置 failed——整任务
        failed 仅限 resolve_spaces/list_spaces 整体失败（D7 终态语义）。
        """
        row = await self._jobs.load(job_id)
        if row is None:
            return "gone"
        status: str = row["status"]
        if status in _JOB_TERMINAL_STATUSES:
            return status
        if status == "pending":
            if not await self._jobs.transition(
                job_id,
                expect={"pending"},
                to="running",
                fields={"started_at": datetime.now(UTC)},
            ):
                return "aborted"

        try:
            client = self._client_provider()
        except Exception as exc:  # noqa: BLE001 —— 凭据缺失/SDK 构建失败归任务失败
            await self._fail_job(job_id)
            BusinessLog(
                message=f"kb 导入任务客户端构建失败（{type(exc).__name__}）",
                action="kb_import_job",
                entity="kb_import_job",
                entity_id=job_id,
            ).warning(exc)
            return "failed"

        try:
            spaces = await resolve_spaces(client)
        except FeishuClientError:
            await self._fail_job(job_id)
            raise

        cursor = _migrate_cursor(row.get("cursor"))
        progress: dict[str, int] = {**FIVE_ZERO_PROGRESS, **(row.get("progress") or {})}
        failures: list[dict[str, Any]] = list(row.get("failures") or [])
        stats: dict[str, Any] = dict(row.get("stats") or {})
        user_id = str(row["user_id"])
        trigger = str(row.get("trigger") or "manual")

        # 作用域（D3）：manual=全部可读空间；scheduled=可读空间 ∩ 用户本地飞书行
        # distinct space_ids（零本地行空间显式设门跳过+info 日志——新空间首导走
        # 手动，绝不因 scheduled 顺带首导）。
        local_space_ids = await self._docs.list_local_space_ids(user_id)
        local_space_set = set(local_space_ids)
        if trigger == "scheduled":
            scope = []
            for space in spaces:
                if space.space_id in local_space_set:
                    scope.append(space)
                else:
                    BusinessLog(
                        message=(
                            f"kb 同步作用域跳过（scheduled 零本地行空间——首导走手动）："
                            f"space_id={space.space_id} name={space.name}"
                        ),
                        action="kb_import_scope_gate",
                        entity="kb_import_job",
                        entity_id=job_id,
                    ).info()
        else:
            scope = list(spaces)

        # 远端消失空间（D8：本地有行、list_spaces 无）——保守静默+warning 日志
        # （space_id 属内部标识不进 failures/响应）；stats.spaces 记 local_rows
        # 可观测；回收=手动 §4.5 删除（现状语义）。
        readable_ids = {s.space_id for s in spaces}
        disappeared: dict[str, int] = {}
        for sid in local_space_ids:
            if sid in readable_ids:
                continue
            rows = await self._docs.list_local_rows(user_id, space_id=sid)
            disappeared[sid] = len(rows)
            BusinessLog(
                message=(
                    f"kb 远端消失空间静默跳过（本地 {len(rows)} 行保留——回收走手动"
                    f" §4.5 删除）：space_id={sid}"
                ),
                action="kb_import_scope_gate",
                entity="kb_import_job",
                entity_id=job_id,
            ).warning()
        for sid, count in disappeared.items():
            stats["spaces"] = _merge_space_stats(stats.get("spaces"), {
                "space_id": sid,
                "name": "",
                "total": 0,
                "imported": 0,
                "failed": 0,
                "skipped": 0,
                "deleted": 0,
                "local_rows": count,
            })

        # ---- 阶段一（D2）：全量 walk 作用域内未完成空间 + 各空间 plan ----
        # 评审 P3（断点续跑窗内空间级失败条目防重复/陈旧）：对本轮将重 walk（非
        # done）的空间，先剔除其既有 space_walk_failed 条目再重试登记——重试成功
        # → 陈旧条目不残留；仍失败 → 本轮重新登记恰一条（failure_summary 计数不
        # 虚高）；done 空间条目不受影响。条目无 space_id 键（内部标识不进条目），
        # 按 title+category 匹配；同名空间且同轮重试时相互剔除后各自重新登记，
        # 终态仍正确。
        retry_titles = {
            f"知识空间 {s.name or '未知'}"
            for s in scope
            if s.space_id not in cursor["done_spaces"]
        }
        if retry_titles:
            failures[:] = [
                e
                for e in failures
                if not (
                    isinstance(e, dict)
                    and e.get("category") == CATEGORY_SPACE_WALK_FAILED
                    and e.get("title") in retry_titles
                )
            ]
        plans: dict[str, _SpacePlan] = {}
        for space in scope:
            if space.space_id in cursor["done_spaces"]:
                continue  # D5：done 空间续跑跳过 walk/判定/删除（防整文件重拉）
            space_id = space.space_id
            try:
                walk = await client.walk_space_tree(space_id)
            except FeishuClientError as exc:
                # D7：walk 整体抛异常（连接层）同走空间级失败分支——该空间零导入
                # 零删除、不落 done（下次同步重试），其余空间继续。
                BusinessLog(
                    message=(
                        f"kb 空间遍历失败（连接层）：space_id={space_id}"
                        f" name={space.name} {_error_code_of(exc)}"
                    ),
                    action="kb_import_walk_error",
                    entity="kb_import_job",
                    entity_id=job_id,
                ).warning(exc)
                failures.append(_space_walk_failed_entry(space.name, _error_code_of(exc)))
                plans[space_id] = _SpacePlan(
                    space_id=space_id, name=space.name, plan=SyncPlan(), units=[],
                    local_by_token={}, tokens=frozenset(), obj_map={},
                    walk_incomplete=True, failed=True,
                )
                stats["spaces"] = _merge_space_stats(stats.get("spaces"), {
                    "space_id": space_id, "name": space.name, "total": 0,
                    "imported": 0, "failed": 0, "skipped": 0, "deleted": 0,
                })
                continue
            if walk.root_error:
                # D7：根层子树失败（整空间不可达）→ 空间级失败条目（仅此一条——
                # 根层失败不重复走子树 errors 登记，避免同源双计）；零导入零删除、
                # 处理完显式 continue 不落删除段；其余空间继续；不置 failed。
                BusinessLog(
                    message=(
                        f"kb 空间级失败（根层遍历失败）：space_id={space_id}"
                        f" name={space.name}"
                        f" {_error_code_of(walk.errors[0] if walk.errors else '')}"
                    ),
                    action="kb_import_walk_error",
                    entity="kb_import_job",
                    entity_id=job_id,
                ).warning()
                failures.append(
                    _space_walk_failed_entry(
                        space.name, _error_code_of(walk.errors[0] if walk.errors else "")
                    )
                )
                plans[space_id] = _SpacePlan(
                    space_id=space_id, name=space.name, plan=SyncPlan(), units=[],
                    local_by_token={}, tokens=frozenset(), obj_map={},
                    walk_incomplete=True, failed=True,
                )
                stats["spaces"] = _merge_space_stats(stats.get("spaces"), {
                    "space_id": space_id, "name": space.name, "total": 0,
                    "imported": 0, "failed": 0, "skipped": 0, "deleted": 0,
                })
                continue
            if space_id not in cursor[_CURSOR_REGISTERED_KEY]:
                # walk errors 仅首趟登记（D5 显式标记——不能用游标 0 推断，零单元
                # 空间每次续跑会重复登记）。评审 P3：failures 只存归一短语+错误码
                # ——原始异常文本（含 parent token 等内部标识）仅落服务端日志，
                # 不经 §4.9 端点外泄。
                for err in walk.errors:
                    BusinessLog(
                        message=(
                            f"kb walk 子树遍历失败留痕：space_id={space_id}"
                            f" {str(err)[:500]}"
                        ),
                        action="kb_import_walk_error",
                        entity="kb_import_job",
                        entity_id=job_id,
                    ).warning()
                    failures.append(
                        {
                            # title 兜底用「未知」（评审 P3）：内部标识 space_id 不进
                            # failures[]——§4.9 REST 外泄面纪律，与
                            # _space_walk_failed_entry 兜底形态一致
                            "title": f"知识空间 {space.name or '未知'} 子树",
                            "category": CATEGORY_PERMISSION_DENIED,
                            "message": f"子树遍历失败，已跳过（{_error_code_of(err)}）",
                            "document_id": None,
                        }
                    )
                cursor[_CURSOR_REGISTERED_KEY].append(space_id)
            units = _walk_nodes_to_units(walk)
            local_rows = await self._docs.list_local_rows(user_id, space_id=space_id)
            local_by_token = {doc.node_token: doc for doc in local_rows}
            # tokens/obj_map 前移（评审 P1）：判定序④重拉侧 map_blocks 须与 ingest
            # 同参（known_node_tokens/obj_map 全量供给——mention_doc 解析同源），
            # 只依赖本空间 units（D9 per-space 隔离）。
            tokens = frozenset(u.node_token for u in units)
            obj_map = {u.node_token: u.obj_token for u in units}
            deferred: list[RemoteUnit] = []  # per-space 局部收集器（D9 结构消除）

            def _defer_step4_pull(unit: RemoteUnit) -> str:
                deferred.append(unit)
                return _DEFERRED_STEP4_SENTINEL

            plan = compute_sync_plan(units, local_by_token, content_hash_fn=_defer_step4_pull)
            plan = await self._resolve_deferred_step4(
                plan, local_by_token, deferred=deferred,
                tokens=tokens, obj_map=obj_map, space_id=space_id,
            )
            # P1 完成性门原料（per-space）：walk.errors（子树失败即停）/截断（深度
            # 6/节点 2000 上限）→ units 缺席 ≠ 远端已删除——删除段见下方门
            walk_incomplete = (
                bool(walk.errors) or walk.truncated_nodes > 0 or walk.truncated_depth > 0
            )
            plans[space_id] = _SpacePlan(
                space_id=space_id, name=space.name, plan=plan, units=units,
                local_by_token=local_by_token, tokens=tokens, obj_map=obj_map,
                walk_incomplete=walk_incomplete,
            )

        # D2：total_docs 触发时快照——阶段一一次写定不随执行跳增（api.md §4.9
        # 「按触发时快照计数」）；续跑保留既有快照（done 空间未重 walk，重 derive
        # 会缩水）。
        planned_total = sum(len(p.plan.units) for p in plans.values() if not p.failed)
        if not progress["total_docs"]:
            progress["total_docs"] = planned_total
        # 阶段一落列：cursor（迁移形态+首趟登记标记）/五数/失败清单/stats 一次写定
        await self._jobs.transition(
            job_id,
            expect={"running"},
            to="running",
            fields={
                "cursor": cursor,
                "progress": progress,
                "failures": failures,
                "stats": stats,
            },
        )

        # ---- 阶段二（D2）：逐空间执行 ----
        for space in scope:
            sp = plans.get(space.space_id)
            if sp is None:
                continue  # done 空间（续跑）——walk/判定/删除已在上次会话完成
            space_id = sp.space_id
            if sp.failed:
                continue  # D7：空间级失败显式 continue——零导入零删除不落删除段
            # per-space 计数（续跑自 stats.spaces 既有条目累加；聚合五数为权威，
            # 本分解为可观测面——崩溃窗内允许粗粒度）
            prev_entry = next(
                (
                    e
                    for e in (stats.get("spaces") or [])
                    if isinstance(e, dict) and str(e.get("space_id") or "") == space_id
                ),
                None,
            )
            space_imported = int((prev_entry or {}).get("imported") or 0)
            space_failed = int((prev_entry or {}).get("failed") or 0)
            space_skipped = int((prev_entry or {}).get("skipped") or 0)
            space_deleted = int((prev_entry or {}).get("deleted") or 0)
            start_index = int(cursor["spaces"].get(space_id, 0))
            for index, unit in enumerate(sp.plan.units):
                if index < start_index:
                    continue  # 断点续跑：已推进段零重复拉取
                if unit.action == "skip_trace":
                    progress["skipped_docs"] += 1
                    space_skipped += 1
                    failures.append(_skip_trace_entry(unit.remote))
                else:
                    existing = sp.local_by_token.get(unit.remote.node_token)
                    if existing is not None:
                        # 重导=整文档单元替换（api.md §4.7）：§4.5 同款三存储级联
                        # 先删后建——替换删除不计入 stats.deleted_docs（净效果是
                        # 替换非删除）
                        await self._cascade_delete(
                            existing, user_id=user_id, job_id=job_id, space_id=space_id
                        )
                    imported, entry = await self._import_unit(
                        unit.remote,
                        space_id=space_id,
                        client=client,
                        user_id=user_id,
                        tokens=sp.tokens,
                        obj_map=sp.obj_map,
                    )
                    if imported:
                        progress["imported_docs"] += 1
                        space_imported += 1
                    else:
                        progress["failed_docs"] += 1
                        space_failed += 1
                        if entry is not None:
                            failures.append(entry)
                progress["processed_docs"] += 1
                cursor["spaces"][space_id] = index + 1
                # 逐单元推进落列（per-space 断点游标 + 五数 + 失败清单；乐观卫
                # expect=running）
                await self._jobs.transition(
                    job_id,
                    expect={"running"},
                    to="running",
                    fields={
                        "cursor": cursor,
                        "progress": progress,
                        "failures": failures,
                    },
                )

            # 删除段（C5=(a)，per-space 删除门 D6）：差集 → §4.5 同款三存储级联；
            # 幂等（行已删 no-op）。删除只对「本空间完整 walk 证明远端已不存在」的
            # 差集执行——
            # ① walk 不完整（子树失败/截断）：units 缺席 ≠ 已删除，本空间跳过删除
            #    留待下次完整 walk（导入段不受影响，照常推进）；
            # ② 远端零文档单元而本地非空：「空响应」不判「已清空」（API 静默空集
            #    防御）——真清空的空间走手动 §4.5 删除，diff 永不承担全删动作。
            deletions = sp.plan.deletions
            if sp.walk_incomplete:
                deletions = []
                BusinessLog(
                    message=(
                        f"kb 差集删除跳过：space_id={space_id} walk 不完整（子树失败/"
                        "截断）——远端状态未知，留待下次完整遍历（P1 完成性门）"
                    ),
                    action="kb_import_deletion_gate",
                    entity="kb_import_job",
                    entity_id=job_id,
                ).warning()
            elif not sp.units and sp.local_by_token:
                deletions = []
                BusinessLog(
                    message=(
                        f"kb 差集删除跳过：space_id={space_id} 远端零文档单元而本地"
                        f" {len(sp.local_by_token)} 行——空响应不判已清空（P1 完成性"
                        "门，真清空走手动删除）"
                    ),
                    action="kb_import_deletion_gate",
                    entity="kb_import_job",
                    entity_id=job_id,
                ).warning()
            deleted = 0
            for doc in deletions:
                if await self._cascade_delete(
                    doc, user_id=user_id, job_id=job_id, space_id=space_id
                ):
                    deleted += 1
            if deleted:
                # 计数入 stats 不进五数（api.md §4.7 钉注）；跨断点续跑累加（重删幂等）
                stats["deleted_docs"] = int(stats.get("deleted_docs") or 0) + deleted
                space_deleted += deleted
            # D10：stats.spaces per-space 条目 + 每空间结束 transition 一次落列
            # （cursor/progress/failures/stats 同点持久——stats.deleted_docs/
            # stats.spaces 随点落列防续跑丢计数）
            stats["spaces"] = _merge_space_stats(stats.get("spaces"), {
                "space_id": space_id,
                "name": sp.name,
                "total": len(sp.plan.units),
                "imported": space_imported,
                "failed": space_failed,
                "skipped": space_skipped,
                "deleted": space_deleted,
            })
            cursor["done_spaces"].append(space_id)
            await self._jobs.transition(
                job_id,
                expect={"running"},
                to="running",
                fields={
                    "cursor": cursor,
                    "progress": progress,
                    "failures": failures,
                    "stats": stats,
                },
            )

        # 终态（D10 补写 failures——既有缺陷：终态只写 finished_at/progress/stats，
        # 最后空间的条目会静默丢失）
        await self._jobs.transition(
            job_id,
            expect={"running"},
            to="completed",
            fields={
                "finished_at": datetime.now(UTC),
                "progress": progress,
                "stats": stats,
                "failures": failures,
            },
        )
        BusinessLog(
            message=(
                f"kb 导入任务完成：spaces={len(scope)} total={progress['total_docs']}"
                f" imported={progress['imported_docs']} failed={progress['failed_docs']}"
                f" skipped={progress['skipped_docs']}"
                f" deleted={int(stats.get('deleted_docs') or 0)}"
            ),
            action="kb_import_job",
            entity="kb_import_job",
            entity_id=job_id,
        ).info()
        return "completed"

    async def _fail_job(self, job_id: str) -> None:
        await self._jobs.transition(
            job_id,
            expect=set(JOB_REQUEUE_STATUSES),
            to="failed",
            fields={"finished_at": datetime.now(UTC)},
        )

    async def _resolve_deferred_step4(
        self,
        plan: SyncPlan,
        local_by_token: dict[str, LocalDoc],
        *,
        deferred: list[RemoteUnit],
        tokens: frozenset[str],
        obj_map: dict[str, str],
        space_id: str,
    ) -> SyncPlan:
        """④ 候选精判：重拉内容 → content_hash 同源比对——相同则移出计划（⑤ 出口）。

        `deferred` 由调用方按空间传入（D9 结构消除——收集器为每空间局部列表，
        实例字段会在连续空间间串状态）；tokens/obj_map/space_id 全量透传重拉侧
        （评审 P1）：与 ingest 同参是「同源比对」的结构前提——mention_doc 解析与
        sheet 回填两侧不一致时 hash 恒异 → obj_edit_time 缺失文档每轮恒判「变更」
        级联重导死循环。"""
        if not deferred:
            return plan
        deferred_tokens = {u.node_token for u in deferred}
        kept: list[PlanUnit] = []
        for plan_unit in plan.units:
            remote = plan_unit.remote
            if (
                plan_unit.action == "import"
                and not remote.obj_edit_time
                and remote.node_token in deferred_tokens
                and remote.node_token in local_by_token
            ):
                local = local_by_token[remote.node_token]
                pulled = await self._pull_content_hash(
                    remote, tokens=tokens, obj_map=obj_map, space_id=space_id
                )
                if pulled == (local.content_hash or ""):
                    continue  # ④ 相同 → 未变更（不计 total_docs）
            kept.append(plan_unit)
        plan.units = kept
        return plan

    # ---- 单元导入 ----

    async def _import_unit(
        self,
        unit: RemoteUnit,
        *,
        space_id: str,
        client: FeishuClient,
        user_id: str,
        tokens: frozenset[str],
        obj_map: dict[str, str],
    ) -> tuple[bool, dict[str, Any] | None]:
        """重导单文档单元；返回 (imported, 失败条目|None)。

        失败分类清单重试（ARCH B20 行）：瞬态类（block/attachment 下载）有界重试
        UNIT_MAX_ATTEMPTS 次（令牌桶节流）；确定性失败（白名单/超限/装配）一次定裁决。
        """
        if unit.obj_type == "docx":
            return await self._import_docx_unit(
                unit, space_id=space_id, client=client, user_id=user_id,
                tokens=tokens, obj_map=obj_map,
            )
        return await self._import_file_unit(
            unit, space_id=space_id, client=client, user_id=user_id
        )

    async def _import_docx_unit(
        self,
        unit: RemoteUnit,
        *,
        space_id: str,
        client: FeishuClient,
        user_id: str,
        tokens: frozenset[str],
        obj_map: dict[str, str],
    ) -> tuple[bool, dict[str, Any] | None]:
        blocks, entry = await self._fetch_blocks(unit, client)
        if blocks is None:
            return False, entry  # 重试终败：失败条目随返回登记
        try:
            doc_id = await self._ingest_docx(
                unit, blocks=blocks, space_id=space_id, user_id=user_id,
                tokens=tokens, obj_map=obj_map, client=client,
            )
        except Exception as exc:  # noqa: BLE001 —— 装配/落桶/建行失败归类 normalize_failed
            BusinessLog(
                message=f"kb 导入装配失败（{type(exc).__name__}）",
                action="kb_import_unit",
                entity="kb_document",
                entity_id=unit.node_token,
            ).warning(exc)
            return False, _failure_entry(
                unit, CATEGORY_NORMALIZE_FAILED, f"文档装配失败：{type(exc).__name__}"
            )
        self._pipeline.enqueue(doc_id)  # G10：行建成进流水线即计（其后失败不回写）
        return True, None

    async def _import_file_unit(
        self, unit: RemoteUnit, *, space_id: str, client: FeishuClient, user_id: str
    ) -> tuple[bool, dict[str, Any] | None]:
        ext = unit.title.rsplit(".", 1)[-1].lower() if "." in unit.title else ""
        if ext not in kb_settings.allowed_types:
            # 白名单外（api.md §4.7 钉注：附件类型与大小同上传白名单）——先拒零下载
            return False, _failure_entry(
                unit, CATEGORY_ATTACHMENT_UNSUPPORTED, f"附件类型不支持（.{ext or '无扩展名'}）"
            )
        data, entry = await self._download_attachment(unit, client)
        if data is None:
            return False, entry  # 重试终败/超限：失败条目随返回登记
        if len(data) > kb_settings.max_file_mb * 1024 * 1024:
            # 纵深防御（封顶读已保证下游不越限——本卫防 max_bytes 缺省路径回归；
            # SDK 非流式，内存峰值面见 feishu_client._read_download_stream 注记）
            return False, _failure_entry(
                unit,
                CATEGORY_ATTACHMENT_UNSUPPORTED,
                f"附件超过大小上限（{kb_settings.max_file_mb}MB）",
            )
        try:
            doc_id = await self._ingest_file(
                unit, ext=ext, data=data, user_id=user_id, space_id=space_id
            )
        except Exception as exc:  # noqa: BLE001 —— 落桶/建行失败
            BusinessLog(
                message=f"kb 附件入库失败（{type(exc).__name__}）",
                action="kb_import_unit",
                entity="kb_document",
                entity_id=unit.node_token,
            ).warning(exc)
            return False, _failure_entry(
                unit, CATEGORY_NORMALIZE_FAILED, f"附件入库失败：{type(exc).__name__}"
            )
        self._pipeline.enqueue(doc_id)  # G10
        return True, None

    async def _fetch_blocks(
        self, unit: RemoteUnit, client: FeishuClient
    ) -> tuple[list[Any] | None, dict[str, Any] | None]:
        """blocks 拉取（瞬态有界重试）；终败 → (None, block_fetch_failed 条目)。"""
        last_error: Exception | None = None
        for attempt in range(UNIT_MAX_ATTEMPTS):
            if attempt:
                await self._bucket.acquire()
            try:
                result = await client.list_document_blocks(unit.obj_token)
                return list(result.items), None
            except FeishuClientError as exc:
                last_error = exc
        BusinessLog(
            message=f"kb blocks 拉取重试耗尽（{last_error}）",
            action="kb_import_unit",
            entity="kb_document",
            entity_id=unit.node_token,
        ).warning(last_error)
        return None, _failure_entry(
            unit, CATEGORY_BLOCK_FETCH_FAILED, "文档块拉取失败（重试耗尽）"
        )

    async def _download_attachment(
        self, unit: RemoteUnit, client: FeishuClient
    ) -> tuple[bytes | None, dict[str, Any] | None]:
        """附件下载（瞬态有界重试；评审 P2：max_bytes 封顶读——超限提前终止弃流、
        不向下传递超大产物；SDK 非流式的内存峰值面见 client `_read_download_stream`
        注记）。终败 → (None, 分类条目)：超限=attachment_unsupported（确定性不重试）；
        下载失败=attachment_download_failed（瞬态重试）。

        通道：`download_file`（云空间文件正解）——media.download 对 wiki file 节点
        恒 403 空体（2026-11-25 三通道对照探针实证）。"""
        max_bytes = kb_settings.max_file_mb * 1024 * 1024
        last_error: Exception | None = None
        for attempt in range(UNIT_MAX_ATTEMPTS):
            if attempt:
                await self._bucket.acquire()
            try:
                return (
                    await client.download_file(unit.obj_token, max_bytes=max_bytes),
                    None,
                )
            except FeishuAttachmentTooLargeError:
                # 确定性失败不重试——重试只救抖动不救裁决
                return None, _failure_entry(
                    unit,
                    CATEGORY_ATTACHMENT_UNSUPPORTED,
                    f"附件超过大小上限（{kb_settings.max_file_mb}MB）",
                )
            except FeishuClientError as exc:
                last_error = exc
        BusinessLog(
            message=f"kb 附件下载重试耗尽（{last_error}）",
            action="kb_import_unit",
            entity="kb_document",
            entity_id=unit.node_token,
        ).warning(last_error)
        return None, _failure_entry(
            unit, CATEGORY_ATTACHMENT_DOWNLOAD_FAILED, "附件下载失败（重试耗尽）"
        )

    async def _build_docx_tree(
        self,
        *,
        blocks: list[Any],
        space_id: str,
        node_token: str,
        title: str,
        obj_type: str,
        obj_edit_time: int | None,
        catalog_ids: Sequence[str],
        catalog_path: Sequence[str],
        tokens: frozenset[str],
        obj_map: dict[str, str],
        client: FeishuClient,
    ) -> tuple[IrNode, FeishuMappingResult, SheetBackfillReport]:
        """SDK 直读共享构建段（评审 P1：判定序④「同源比对」的结构前提）——ingest
        与 `_pull_content_hash` 共用同一组合：`map_blocks`（tokens/obj_map 全量供给
        ——mention_doc 解析同源）→ `build_document_node` → catalog 链（C9=(a)）→
        `attach_block_tree` → sheet(30) 装配后回填（§1.18 v1.20 30 行——失败保留
        占位不算文档失败，27 行 image 先例同款；超限截断计数留痕原料）。

        本地 content_hash 是回填后 ir.json 的切分产物；重拉侧缺回填段或 tokens/
        obj_map 缺供时，含 sheet 块或树内 mention_doc 引用的文档两侧 hash 恒异 →
        ④ 判定序（obj_edit_time 缺失/0）下每轮同步恒判「变更」级联重导死循环。
        """
        mapping = map_blocks(
            blocks,
            space_id=space_id,
            node_token=node_token,
            known_node_tokens=tokens,
            node_token_by_obj_token=obj_map,
        )
        doc_node = build_document_node(
            node_token=node_token,
            title=title,
            obj_type=obj_type,
            obj_edit_time=obj_edit_time,
            space_id=space_id,
        )
        doc_node.catalog_ids = list(catalog_ids)  # C9=(a)：含自身标题物化链
        doc_node.catalog_path = list(catalog_path)
        attach_block_tree(doc_node, mapping.refs, root_order=mapping.root_order)

        async def _fetch_sheet_values(sheet_token: str) -> SheetValuesData:
            return await client.fetch_sheet_values(sheet_token)

        backfill = await backfill_sheet_placeholders(doc_node, _fetch_sheet_values)
        return doc_node, mapping, backfill

    async def _ingest_docx(
        self,
        unit: RemoteUnit,
        *,
        blocks: list[Any],
        space_id: str,
        user_id: str,
        tokens: frozenset[str],
        obj_map: dict[str, str],
        client: FeishuClient,
    ) -> str:
        """SDK 直读入库：blocks → IR（含内容层）→ 建行 chunking → 图片回填 → ir.json。

        行以 status="chunking" 建成——IR 已就位，流水线自切分段续跑（chunking →
        indexing → ready）；宕机残留行经启动钩子文档重入队承接（中间态在
        _KB_REQUEUE_STATUSES 内）。content_hash 由流水线 chunking 段写入（OQ-34）。

        **KB 图片管线批 2（REQ-072/A58）**：图片占位回填须在文档行建成之后
        （kb_images.doc_id FK→kb_documents.id），故顺序为「建行 → 图片回填 → ir.json」；
        回填失败/关闭只保留占位（零文档级失败），ir.json 仍写完整树。行建成后的
        任一步失败 → 级联删行后上抛（保持「失败不残留 chunking 行」的既有语义）。
        """
        doc_node, mapping, backfill = await self._build_docx_tree(
            blocks=blocks,
            space_id=space_id,
            node_token=unit.node_token,
            title=unit.title,
            obj_type=unit.obj_type,
            obj_edit_time=unit.obj_edit_time,
            catalog_ids=unit.catalog_ids,
            catalog_path=unit.catalog_path,
            tokens=tokens,
            obj_map=obj_map,
            client=client,
        )
        doc_id = uuid.uuid4()
        degraded = dict(mapping.degraded_blocks)
        for key, count in backfill.degraded_delta().items():
            degraded[key] = degraded.get(key, 0) + count
        parse_meta: dict[str, Any] = {
            "pages": None,
            "tables": sum(1 for ref in mapping.refs if ref.node.type.value == "table"),
            "code_blocks": sum(1 for ref in mapping.refs if ref.node.type.value == "code"),
            "parser": PARSER_FEISHU_BLOCKS,  # A34 GWT#1 通道标识（api.md §4.7 钉注）
            "feishu": build_feishu_parse_meta(
                space_id=space_id,
                node_token=unit.node_token,
                obj_type=unit.obj_type,
                obj_edit_time=unit.obj_edit_time,
                degraded_blocks=degraded,
            ),
        }
        sheet_backfill_block = backfill.parse_meta_block()
        if sheet_backfill_block:
            parse_meta["feishu"]["sheet_backfill"] = sheet_backfill_block
        # P2-3：建行前先写一版占位 ir.json（幂等可重入）——消除「建行 → ir.json」间进程
        # 重启留下的无 ir.json chunking 行（启动钩子重入队时读得到树）；回填完成后再写
        # 正式版（代码在 try 内 put_ir_json 覆盖）。
        await put_ir_json(user_id, str(doc_id), doc_node, client=self._minio_factory())
        await self._docs.create(
            {
                "id": doc_id,
                "user_id": _as_uuid(user_id),
                "doc_type": "docx",
                "title": (unit.title or unit.node_token)[:512],
                "source_url": None,
                "file_object_key": None,  # SDK 直读无原件（正文即 blocks）
                "file_size_bytes": None,
                "status": "chunking",
                "fail_reason": None,
                "chunk_count": 0,
                "parse_meta": parse_meta,
                "catalog_ids": list(unit.catalog_ids),
                "catalog_path": catalog_path_string(unit.catalog_path),
            }
        )
        try:
            image_report = await self._backfill_images(
                doc_node, doc_id=str(doc_id), user_id=user_id
            )
            await put_ir_json(user_id, str(doc_id), doc_node, client=self._minio_factory())
            # P3：零图片文档不写 image_backfill 块（噪音清理——total=0 时不投影）
            image_block = (
                image_report.parse_meta_block()
                if image_report.enabled and image_report.total > 0
                else None
            )
            if image_block:
                await self._docs.update_feishu_parse_meta_block(
                    str(doc_id), "image_backfill", image_block
                )
        except Exception:
            # 行已建成后失败：级联删行（保持既有「失败不残留 chunking 行」语义），
            # 由上抛进入 process_job 的失败计数面。P2-4：同时 best-effort 清 MinIO
            # `kb/{user}/{doc}/` 前缀（覆盖 img/ 与 orig. 与原占位 ir.json——回填阶段
            # 可能已落净化件/原图，DB 行级联删不覆盖对象）。
            await self._docs.delete_cascade(str(doc_id), user_id=user_id)
            try:
                await self._purger.purge(user_id=user_id, doc_id=str(doc_id))
            except Exception:  # noqa: BLE001 —— 对象清理失败不掩盖主异常（best-effort）
                pass
            raise
        return str(doc_id)

    async def _backfill_images(
        self, doc_node: Any, *, doc_id: str, user_id: str
    ) -> Any:
        """图片占位回填（`kb.image.enabled=false` 时函数内部零 IO 直返关闭报告）。

        零异常逃逸保证在 `backfill_image_placeholders` 内部（图片级失败不上调文档级）；
        spec 读取走 worker 既有快照供给缝（热更对下次导入生效）。
        """
        from app.rag.image_backfill import backfill_image_placeholders

        spec = self._spec_payload_provider() or {}
        return await backfill_image_placeholders(
            doc_node, doc_id=doc_id, user_id=user_id, spec=spec
        )

    async def _ingest_file(
        self, unit: RemoteUnit, *, ext: str, data: bytes, user_id: str, space_id: str
    ) -> str:
        """附件入库：原件落 MinIO（对象先于记录）→ 建行 pending（走归一化管线）。

        parse_meta 预置 feishu 四键（同步 diff 寻址）——归一化产物在流水线
        normalizing 段合并保留该键（pipeline._run_normalizing）。
        """
        from app.rag.feishu_client import store_attachment

        doc_id = uuid.uuid4()
        key = await store_attachment(
            user_id, str(doc_id), unit.title, data, minio_client=self._minio_factory()
        )
        return await self._docs.create(
            {
                "id": doc_id,
                "user_id": _as_uuid(user_id),
                "doc_type": ext,
                "title": (unit.title or unit.node_token)[:512],
                "source_url": None,
                "file_object_key": key,
                "file_size_bytes": len(data),
                "status": "pending",
                "fail_reason": None,
                "chunk_count": 0,
                "parse_meta": {
                    "feishu": build_feishu_parse_meta(
                        space_id=space_id,
                        node_token=unit.node_token,
                        obj_type=unit.obj_type,
                        obj_edit_time=unit.obj_edit_time,
                        degraded_blocks={},
                    )
                },
                "catalog_ids": list(unit.catalog_ids),
                "catalog_path": catalog_path_string(unit.catalog_path),
            }
        )

    # ---- content_hash 兜底（判定序④）与级联删除（C5=(a)）----

    async def _pull_content_hash(
        self,
        unit: RemoteUnit,
        *,
        tokens: frozenset[str],
        obj_map: dict[str, str],
        space_id: str,
    ) -> str:
        """④ 兜底判据：重拉内容 → 与 kb_documents.content_hash 同源口径的 sha256。

        docx：blocks → **共享构建段**（`_build_docx_tree`——tokens/obj_map 全量供给
        + sheet(30) 回填，评审 P1：与 ingest 同组合是同源比对的结构前提；config 取
        `ChunkingConfig()` 缺省不影响 hash——B19 方案 A 起 document_content_hash 由
        叶子单元文本 + 标题结构清单构成，仍与切分窗配置无关）→ 全文扁平正文 +
        结构清单 hash；file：下载原件 → 归一化正文 → 同口径 hash。拉取失败 →
        哨兵值（与本地恒异 → 保守重导，不静默跳过）。
        """
        try:
            from app.rag.chunker import ChunkingConfig, chunk_forest

            if unit.obj_type == "docx":
                client = self._client_provider()
                result = await client.list_document_blocks(unit.obj_token)
                doc_node, _mapping, _backfill = await self._build_docx_tree(
                    blocks=list(result.items),
                    space_id=space_id,
                    node_token=unit.node_token,
                    title=unit.title,
                    obj_type=unit.obj_type,
                    obj_edit_time=unit.obj_edit_time,
                    catalog_ids=unit.catalog_ids,
                    catalog_path=unit.catalog_path,
                    tokens=tokens,
                    obj_map=obj_map,
                    client=client,
                )
                results = await asyncio.to_thread(
                    chunk_forest, doc_node, config=ChunkingConfig()
                )
            else:
                from app.rag.normalizers import normalize_document

                client = self._client_provider()
                ext = unit.title.rsplit(".", 1)[-1].lower() if "." in unit.title else "txt"
                # 有意不封顶（max_bytes=None）：封顶会把超限文件在 diff 阶段判为恒
                # 变更；未变文件靠 hash 相等跳过、真变了才在入库处按
                # attachment_unsupported 失败——评审确认此口径
                data = await client.download_file(unit.obj_token)  # 云空间文件通道（与 ingest 同源）
                normalized = await asyncio.to_thread(
                    normalize_document, data, ext, doc_kind="upload", file_object_key=None
                )
                results = await asyncio.to_thread(
                    chunk_forest, normalized.document, config=ChunkingConfig()
                )
            return results[0].document_content_hash if results else ""
        except Exception as exc:  # noqa: BLE001 —— 兜底判据失败=保守重导
            BusinessLog(
                message=f"kb content_hash 兜底拉取失败（{type(exc).__name__}）——保守重导",
                action="kb_import_diff",
                entity="kb_document",
                entity_id=unit.node_token,
            ).warning(exc)
            return "<pull-failed>"

    async def _cascade_delete(
        self, doc: LocalDoc, *, user_id: str, job_id: str = "", space_id: str = ""
    ) -> bool:
        """§4.5 同款三存储级联：pg 行删（chunks FK CASCADE + sources 反向清理）→
        ES 删除腿（B18 seam，None=零操作）→ MinIO 前缀清理 best-effort。

        评审 P2 审计留痕：删除前逐文档 BusinessLog（document_id/node_token/title/
        job_id/space_id，action=kb_import_cascade_delete——多空间 D10：级联删除
        日志加 space_id=）——后台销毁性动作可回查（§4.5 手动删除尚有 kb_purge
        日志，此处对齐审计粒度）。
        返回删除是否发生（行不存在=并发已删 → False，幂等）。
        """
        if not await self._docs.exists(doc.document_id):
            return False
        BusinessLog(
            message=(
                f"kb 差集级联删除：document_id={doc.document_id}"
                f" node_token={doc.node_token} title={doc.title or ''}"
                f" job_id={job_id} space_id={space_id}"
            ),
            action="kb_import_cascade_delete",
            entity="kb_document",
            entity_id=doc.document_id,
        ).info()
        await self._docs.delete_cascade(doc.document_id, user_id=user_id)
        if self._es_indexer is not None:
            try:
                await self._es_indexer.delete_document(
                    kb_doc_id=doc.document_id, user_id=user_id
                )
            except Exception as exc:  # noqa: BLE001 —— ES 腿失败不阻断级联主流程
                BusinessLog(
                    message=f"kb ES 删除腿失败（{type(exc).__name__}）——best-effort 继续",
                    action="kb_import_cascade",
                    entity="kb_document",
                    entity_id=doc.document_id,
                ).warning(exc)
        try:
            await self._purger.purge(user_id=user_id, doc_id=doc.document_id)
        except Exception as exc:  # noqa: BLE001 —— MinIO 抖动不阻断（best-effort）
            BusinessLog(
                message=f"kb MinIO 前缀清理失败（{type(exc).__name__}）——best-effort 继续",
                action="kb_import_cascade",
                entity="kb_document",
                entity_id=doc.document_id,
            ).warning(exc)
        return True


# ---------------------------------------------------------------------------
# 定时全量 diff（api.md §4.7——24h 代码常量；注册见 app/crons/feishu_sync.py）
# ---------------------------------------------------------------------------

#: 定时同步间隔（代码常量，不入 Nacos——api.md §4.7 钉注「间隔 24h（代码常量）」）
SYNC_INTERVAL_SECONDS = 24 * 3600


async def scheduled_sync_once(
    *,
    jobs: KbImportJobRepository,
    docs: FeishuImportDocRepository,
    client_provider: Callable[[], FeishuClient],
    enqueue: Callable[[str], None],
) -> int:
    """定时全量 diff 单轮（crons/feishu_sync.py 周期体）——返回建行数。

    多空间化（D11，2026-11-30 用户裁决全空间遍历）：
    - 撞进行中任务（任意 pending/running）→ 本轮跳过不建行（G7）；
    - 逐空间 walk+判定：每空间 walk 一次供所有 user 共享（惰性缓存——大空间不重
      walk）；完整性门/空响应门/首导门都 per-space（该空间零贡献其余照常——不再
      整轮放弃）；
    - per user×per space diff（循环顺序=外层 users 内层 spaces）；任一 (user,space)
      meaningful → 为该 user 建 1 行（D1 单任务多空间——零变化 REST 面）；
    - 首导门（D3 判定侧锁）：用户零本地行空间跳过+info 日志——新空间首导走手动；
      执行侧同款锁在 worker.process_job（trigger 作用域）；
    - 建行前复查 has_active（G7：多空间 walk 窗口内手动建行防绕过）；
    - 建行日志跨空间聚合（spaces/imports/deletions 汇总）；
    - 判定侧不重拉内容（content_hash_fn=None——④ 单元保守视为候选，建行交 worker
      执行期精确判定）；
    - diff 零变更且无删除 → 不建行（仅日志）；仅删除也建行（轻审 P2 钉明——
      trigger=scheduled、建行五数为 0，删除计数由执行期入 stats.deleted_docs）；
    - 服务对象=已有飞书来源文档的用户（定时 diff 只服务存量导入用户——首导走
      手动）。
    """
    try:
        client = client_provider()
    except Exception as exc:  # noqa: BLE001 —— 凭据缺失/SDK 失败：本轮放弃零建行
        BusinessLog(
            message=f"kb 定时同步客户端构建失败（{type(exc).__name__}）——本轮放弃",
            action="kb_import_sync",
        ).warning(exc)
        return 0
    if await jobs.has_active():
        BusinessLog(
            message="kb 定时同步跳过：已有进行中的导入任务（本轮不建行）",
            action="kb_import_sync",
        ).info()
        return 0
    users = await docs.list_feishu_user_ids()
    if not users:
        return 0
    spaces = await resolve_spaces(client)
    units_by_space: dict[str, list[RemoteUnit] | None] = {}

    async def _space_units(space: Any) -> list[RemoteUnit] | None:
        """per-space walk 惰性缓存（每空间一次共享）；完整性门/空响应门/连接失败
        → None（该空间零贡献其余照常——P1 完成性门 per-space，不再整轮放弃）。"""
        cached = units_by_space.get(space.space_id, _UNSET)
        if cached is not _UNSET:
            return cached  # type: ignore[return-value]
        try:
            walk = await client.walk_space_tree(space.space_id)
        except FeishuClientError as exc:
            BusinessLog(
                message=(
                    "kb 定时同步空间遍历失败（连接层）——该空间零贡献："
                    f"space_id={space.space_id}"
                ),
                action="kb_import_sync",
            ).warning(exc)
            units_by_space[space.space_id] = None
            return None
        # P1 完成性门（判定侧 per-space）：walk 不完整（root_error/子树失败/截断）
        # → 远端状态未知 → 该空间零建行原料（「未知即删」不被授权，api.md §4.7
        # C5=(a) 只授权删「远端已不存在」）
        if (
            walk.root_error
            or walk.errors
            or walk.truncated_nodes > 0
            or walk.truncated_depth > 0
        ):
            BusinessLog(
                message=(
                    "kb 定时同步空间门（walk 不完整/root_error）——该空间零贡献："
                    f"space_id={space.space_id}"
                ),
                action="kb_import_sync",
            ).warning()
            units_by_space[space.space_id] = None
            return None
        units = _walk_nodes_to_units(walk)
        if not units:
            BusinessLog(
                message=(
                    "kb 定时同步空间门（远端零文档单元）——该空间零贡献"
                    "（空响应不判已清空，真清空走手动删除）："
                    f"space_id={space.space_id}"
                ),
                action="kb_import_sync",
            ).warning()
            units_by_space[space.space_id] = None
            return None
        units_by_space[space.space_id] = units
        return units

    created = 0
    for user_id in users:  # 循环顺序=外层 users 内层 spaces（D11）
        local_space_ids = set(await docs.list_local_space_ids(user_id))
        meaningful: list[tuple[Any, SyncPlan]] = []
        for space in spaces:
            if space.space_id not in local_space_ids:
                # 首导门（D3 判定侧锁）：零本地行空间跳过+info 日志——新空间首导
                # 走手动（MS-3；执行侧同款锁在 worker.process_job trigger 作用域）
                BusinessLog(
                    message=(
                        "kb 定时同步首导门跳过（零本地行空间）："
                        f"space_id={space.space_id} name={space.name}"
                    ),
                    action="kb_import_sync",
                ).info()
                continue
            units = await _space_units(space)
            if units is None:
                continue  # 门挡——该空间零贡献其余照常（MS-2）
            local_rows = await docs.list_local_rows(user_id, space_id=space.space_id)
            plan = compute_sync_plan(
                units, {d.node_token: d for d in local_rows}, content_hash_fn=None
            )
            if plan.meaningful:
                meaningful.append((space, plan))
        if not meaningful:
            BusinessLog(
                message=f"kb 定时同步零变更（user={user_id[:8]}…）——不建行",
                action="kb_import_sync",
            ).info()
            continue
        # G7 建行前复查（多空间 walk 窗口内手动建行防绕过——MS-5）
        if await jobs.has_active():
            BusinessLog(
                message=(
                    "kb 定时同步跳过：walk 窗口内出现进行中任务"
                    f"（user={user_id[:8]}… 本轮不建行）"
                ),
                action="kb_import_sync",
            ).info()
            continue
        job_id = await jobs.create_job(
            user_id=user_id, trigger="scheduled", progress=dict(FIVE_ZERO_PROGRESS), stats={}
        )
        enqueue(job_id)
        created += 1
        BusinessLog(
            message=(
                f"kb 定时同步建行：user={user_id[:8]}… job={job_id[:8]}…"
                f" spaces={len(meaningful)}"
                f" imports={sum(1 for _s, p in meaningful for u in p.units if u.action == 'import')}"
                f" deletions={sum(len(p.deletions) for _s, p in meaningful)}"
            ),
            action="kb_import_sync",
        ).info()
    return created


# ---------------------------------------------------------------------------
# 生产装配（api 依赖缝——单测经 dependency_overrides 替换）
# ---------------------------------------------------------------------------

_import_worker_instance: FeishuImportWorker | None = None


def get_import_worker() -> FeishuImportWorker:
    """进程级单例（REST BackgroundTasks / 定时任务 / 启动钩子重入队同缝）。

    首次调用惰性装配：真仓储 + get_default_feishu_client（凭据只经 settings 单例读）
    + KB 入库流水线单例 + MinIO 惰性工厂 + ES 索引器（B18——级联删除 ES 腿接线，
    消费点与签名零改动）。start()/stop() 由宿主 lifespan 承担。
    """
    global _import_worker_instance
    if _import_worker_instance is None:
        from app.rag.indexers.es_indexer import get_kb_es_indexer

        _import_worker_instance = FeishuImportWorker(
            jobs=KbImportJobRepository(),
            docs=FeishuImportDocRepository(),
            client_provider=get_default_feishu_client,
            pipeline=get_kb_pipeline(),
            spec_payload_provider=_default_spec_payload,
            minio_client=get_kb_minio_client,
            es_indexer=get_kb_es_indexer(),
        )
    return _import_worker_instance
