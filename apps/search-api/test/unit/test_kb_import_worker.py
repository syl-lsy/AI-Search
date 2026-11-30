"""unit 层：飞书导入 worker（B 线②③⑤——api.md §4.7 同步 diff 判定序 + §4.9 五数/字面面）。

契约锚点：
- api.md §4.7（五步判定序命中即止：新增→移动〔catalog_path 全串比对〕→obj_edit_time
  变大→缺失/0 才启用 content_hash 兜底→跳过不计 total_docs；重导=整文档单元三存储
  级联替换；附件白名单 pdf/md/txt/docx+20MB 超限 attachment_unsupported；shortcut
  不计文档单元不进五数〔G13〕；imported_docs 计数时点=文档行建成进流水线即计〔G10〕；
  5 QPS 令牌桶代码常量）；
- api.md §4.9（mindnote/slides skipped+1+failures 条目 message「无读取 API，已跳过」、
  sheet/bitable message「本期未实装读取通道」〔C8〕；failure_summary 由 failures 派生
  不落列〔G4〕、skip 类也计入且与 skipped_docs 正交；stats.deleted_docs 不进五数
  〔C5=(a)〕；进度恒等式 processed=imported+failed+skipped）；
- data-model.md §1.17（cursor 断点游标续跑；worker 图外组件 ADR-011；catalog_path
  列=「/」连接串；§1.18 catalog_path 含自身标题——判定序②比对基准）；
- 多空间同步定案 2026-11-30（.zcode/tmp/multi-space-sync-spec-20261130.md）：单任务
  多空间两阶段（D1/D2）、trigger 作用域（D3）、FEISHU_SPACE_ID 停止消费（D4，RT-4
  弃用回归锁）、cursor spaces/done_spaces 形态+legacy 迁移（D5，MW-2/MW-8）、
  per-space 删除门（D6，MW-6）、空间级失败 space_walk_failed（D7，MW-3）、远端消失
  空间（D8，MW-4）、per-space 隔离（D9，MW-7）、聚合与 stats.spaces（D10，MW-1/MW-5）、
  scheduled 多空间化（D11，MS-1~5）。

全假体零网络零 DB（DB 形态归 integration）；令牌桶/重试节奏经注入 clock/sleep 零等待。
"""

import asyncio
import uuid
from typing import Any

import pytest

from app.rag.feishu_client import (
    FeishuAttachmentTooLargeError,
    FeishuClientError,
    NodeInfo,
)
from app.rag.import_worker import (
    CATEGORY_ATTACHMENT_DOWNLOAD_FAILED,
    CATEGORY_ATTACHMENT_UNSUPPORTED,
    CATEGORY_BLOCK_FETCH_FAILED,
    CATEGORY_NORMALIZE_FAILED,
    CATEGORY_PERMISSION_DENIED,
    CATEGORY_SPACE_WALK_FAILED,
    CATEGORY_UNSUPPORTED_TYPE,
    IMPORT_MIN_INTERVAL_S,
    IMPORT_QPS,
    NOT_IMPLEMENTED_READ_TYPES,
    READABLE_OBJ_TYPES,
    UNIT_MAX_ATTEMPTS,
    TRANSIENT_CATEGORIES,
    FeishuImportDocRepository,
    FeishuImportWorker,
    KbImportJobRepository,
    LocalDoc,
    RemoteUnit,
    SyncPlan,
    TokenBucket,
    catalog_path_string,
    compute_sync_plan,
    derive_failure_summary,
    judge_unit_action,
    resolve_spaces,
    scheduled_sync_once,
)

_USER = "00000000-0000-4000-8000-000000000001"

# ---------------------------------------------------------------------------
# 常量组（api.md §4.7 钉注 / data-model §1.17——令牌桶参数为代码常量不入 Nacos）
# ---------------------------------------------------------------------------


def test_rate_constants_pin_5qps() -> None:
    assert IMPORT_QPS == 5
    assert IMPORT_MIN_INTERVAL_S == 0.2  # 5 QPS → 200ms 间隔


def test_category_constants_pin_contract_values() -> None:
    """category 非封闭枚举——实现批钉值域（api.md §4.9；提案建议值）。"""
    assert CATEGORY_UNSUPPORTED_TYPE == "unsupported_type"
    assert CATEGORY_BLOCK_FETCH_FAILED == "block_fetch_failed"
    assert CATEGORY_ATTACHMENT_DOWNLOAD_FAILED == "attachment_download_failed"
    assert CATEGORY_ATTACHMENT_UNSUPPORTED == "attachment_unsupported"
    assert CATEGORY_NORMALIZE_FAILED == "normalize_failed"
    assert CATEGORY_PERMISSION_DENIED == "permission_denied"
    assert READABLE_OBJ_TYPES == frozenset({"docx", "file"})
    assert NOT_IMPLEMENTED_READ_TYPES == frozenset({"sheet", "bitable"})
    assert TRANSIENT_CATEGORIES == frozenset(
        {CATEGORY_BLOCK_FETCH_FAILED, CATEGORY_ATTACHMENT_DOWNLOAD_FAILED}
    )
    assert UNIT_MAX_ATTEMPTS == 3  # 1 首试 + 2 重试


# ---------------------------------------------------------------------------
# 同步 diff 判定序（api.md §4.7 五步命中即止——每步一正一反 + 顺序性）
# ---------------------------------------------------------------------------


def _remote(
    *,
    token: str = "tok1",
    obj_type: str = "docx",
    edit: int | None = 100,
    path: list[str] | None = None,
    title: str = "文档一",
) -> RemoteUnit:
    return RemoteUnit(
        node_token=token,
        obj_token=f"obj-{token}",
        obj_type=obj_type,
        title=title,
        obj_edit_time=edit,
        catalog_ids=[f"fs:node:{t}" for t in (path or [])[:-1]] if path else [],
        catalog_path=path if path is not None else ["文档一"],
    )


def _local(
    *,
    token: str = "tok1",
    edit: int | None = 100,
    path: str = "文档一",
    content_hash: str | None = "a" * 64,
    document_id: str = "11111111-1111-4111-8111-111111111111",
    space_id: str = "sp1",
    title: str | None = None,
) -> LocalDoc:
    return LocalDoc(
        document_id=document_id,
        node_token=token,
        obj_edit_time=edit,
        catalog_path=path,
        content_hash=content_hash,
        space_id=space_id,
        title=title,
    )


def test_step1_local_missing_imports_without_pull() -> None:
    """① 本地无该 node_token → 新增重导；命中即止——content_hash 兜底不被触达。"""
    pulls: list[RemoteUnit] = []
    action = judge_unit_action(
        _remote(edit=999), None, pull_content_hash=pulls.append
    )
    assert action == "import"
    assert pulls == []  # ① 命中即止：④ 重拉未触达（同满足①③归①——①先命中）


def test_step2_catalog_path_change_reimports() -> None:
    """② 本地 catalog_path 全串与远端不同 → 移动/改名重导（比对基准=列全串，
    含自身标题——改标题也命中；轻审 P1-2 钉正）。"""
    pulls: list[RemoteUnit] = []
    action = judge_unit_action(
        _remote(edit=100, path=["根", "新标题"]),
        _local(edit=100, path="根/旧标题"),
        pull_content_hash=pulls.append,
    )
    assert action == "import"
    assert pulls == []  # ② 命中即止（②优先于③④）


def test_step2_move_with_ancestor_change_hits_before_step3() -> None:
    """②优先于③：祖先链变更且 obj_edit_time 同时变大 → 判定序归②（import，
    重拉不触达——顺序性观测点）。"""
    pulls: list[RemoteUnit] = []
    action = judge_unit_action(
        _remote(edit=200, path=["新父", "文档一"]),
        _local(edit=100, path="旧父/文档一"),
        pull_content_hash=pulls.append,
    )
    assert action == "import"
    assert pulls == []


def test_step3_remote_edit_time_bigger_reimports() -> None:
    """③ 远端 obj_edit_time 大于本地记录值 → 变更重导；不触达 content_hash 兜底。"""
    pulls: list[RemoteUnit] = []
    action = judge_unit_action(
        _remote(edit=201), _local(edit=100), pull_content_hash=pulls.append
    )
    assert action == "import"
    assert pulls == []


def test_step3_equal_edit_time_is_unchanged_no_pull() -> None:
    """③ 反例：obj_edit_time 相等 → ⑤ 未变更跳过（不计 total_docs 由 plan 层承担）；
    B5 反例：obj_edit_time 正常时不得触发 content_hash 重拉——拉取调用 0 次。"""
    pulls: list[RemoteUnit] = []
    action = judge_unit_action(
        _remote(edit=100), _local(edit=100), pull_content_hash=pulls.append
    )
    assert action == "unchanged"
    assert pulls == []


def test_step4_only_reachable_when_edit_time_missing_or_zero() -> None:
    """④ 仅 obj_edit_time 缺失/0 可达：重拉内容比对 content_hash——不同才重导。"""
    pulls: list[RemoteUnit] = []

    def _pull(unit: RemoteUnit) -> str:
        pulls.append(unit)
        return "b" * 64

    changed = judge_unit_action(
        _remote(edit=None), _local(edit=100, content_hash="a" * 64), pull_content_hash=_pull
    )
    same = judge_unit_action(
        _remote(edit=0), _local(edit=100, content_hash="b" * 64), pull_content_hash=_pull
    )
    assert changed == "import"
    assert same == "unchanged"
    assert len(pulls) == 2  # 仅④两例各拉一次；①②③路径均未拉取


def test_step4_local_hash_missing_counts_as_changed() -> None:
    """④ 本地 content_hash 缺失（None）→ 视为不同 → 重导（兜底判据失效即保守重导，
    不静默跳过——漏判=内容漂移不入库）。"""
    action = judge_unit_action(
        _remote(edit=0), _local(edit=100, content_hash=None), pull_content_hash=lambda u: "b" * 64
    )
    assert action == "import"


def test_step5_unchanged_not_counted_in_plan_units() -> None:
    """⑤ 未变更 → 跳过，不计入 total_docs（plan.units 不含该单元）。"""
    plan = compute_sync_plan(
        [_remote(edit=100, token="a"), _remote(edit=100, token="b", path=["文档二"])],
        {"a": _local(token="a", edit=100), "b": _local(token="b", edit=100, path="文档二")},
        content_hash_fn=lambda u: "x",
    )
    assert plan.units == []  # 五数 total_docs=0（恒等式 processed=0=0+0+0）


def test_catalog_path_string_joins_with_slash() -> None:
    """catalog_path 列=「/」连接串（data-model §1.7：目录链标题串）。"""
    assert catalog_path_string(["产品手册", "安装指南"]) == "产品手册/安装指南"
    assert catalog_path_string(["顶层文档"]) == "顶层文档"  # C9=(a) 顶层=自身标题


# ---------------------------------------------------------------------------
# compute_sync_plan：shortcut 不计单元（G13）/ unsupported 恒 skip 留痕 / 差集
# ---------------------------------------------------------------------------


def test_plan_excludes_shortcut_and_counts_unsupported_as_skip_trace() -> None:
    units = [
        RemoteUnit(
            node_token="s", obj_token="o", obj_type="docx", title="快捷方式",
            obj_edit_time=1, catalog_ids=[], catalog_path=["快捷方式"], is_shortcut=True,
        ),
        _remote(token="d1", obj_type="docx"),
        _remote(token="mn", obj_type="mindnote", title="调研 mindnote"),
        _remote(token="sh", obj_type="sheet", title="数据表"),
    ]
    plan: SyncPlan = compute_sync_plan(units, {}, content_hash_fn=lambda u: "x")
    # shortcut 不计文档单元不进五数；mindnote/sheet 恒 skip_trace（不进判定序）
    assert [u.remote.node_token for u in plan.units] == ["d1", "mn", "sh"]
    assert plan.units[0].action == "import"
    assert plan.units[1].action == "skip_trace"
    assert plan.units[2].action == "skip_trace"


def test_plan_deletions_is_remote_missing_set() -> None:
    """差集（C5=(a)）：本地有而远端无的 node_token → 级联删除清单。"""
    units = [_remote(token="keep")]
    local_by_token = {
        "keep": _local(token="keep"),
        "gone1": _local(token="gone1", document_id="id-1"),
        "gone2": _local(token="gone2", document_id="id-2"),
    }
    plan = compute_sync_plan(units, local_by_token, content_hash_fn=lambda u: "x")
    assert sorted(d.node_token for d in plan.deletions) == ["gone1", "gone2"]


# ---------------------------------------------------------------------------
# failure_summary 派生（G4：由 failures 按 category 计数，不落列）
# ---------------------------------------------------------------------------


def test_failure_summary_derived_in_first_seen_order_and_counts_skips() -> None:
    failures = [
        {"title": "a", "category": CATEGORY_BLOCK_FETCH_FAILED, "message": "m", "document_id": None},
        {"title": "b", "category": CATEGORY_UNSUPPORTED_TYPE, "message": "m", "document_id": None},
        {"title": "c", "category": CATEGORY_BLOCK_FETCH_FAILED, "message": "m", "document_id": None},
        {"title": "d", "category": CATEGORY_ATTACHMENT_UNSUPPORTED, "message": "m", "document_id": None},
    ]
    summary = derive_failure_summary(failures)
    assert summary == [
        {"category": CATEGORY_BLOCK_FETCH_FAILED, "count": 2},
        {"category": CATEGORY_UNSUPPORTED_TYPE, "count": 1},  # skip 类条目同样计入
        {"category": CATEGORY_ATTACHMENT_UNSUPPORTED, "count": 1},
    ]


def test_failure_summary_empty_for_no_failures() -> None:
    assert derive_failure_summary([]) == []


# ---------------------------------------------------------------------------
# TokenBucket（5 QPS——200ms 注入 clock 零等待断言）
# ---------------------------------------------------------------------------


def test_token_bucket_enforces_200ms_interval_with_injected_clock() -> None:
    now = {"t": 0.0}
    sleeps: list[float] = []

    def _clock() -> float:
        return now["t"]

    async def _sleep(d: float) -> None:
        sleeps.append(d)
        now["t"] += d

    bucket = TokenBucket(clock=_clock, sleep=_sleep)

    async def _drive() -> list[float]:
        await bucket.acquire()  # 首次零等待（不产生 sleep 记录）
        await bucket.acquire()  # 相邻间隔恒 ≥200ms
        await bucket.acquire()
        return sleeps

    sleeps = asyncio.run(_drive())
    assert len(sleeps) == 2  # 首次零等待——只后两次各补足一次
    assert sleeps == [pytest.approx(0.2), pytest.approx(0.2)]  # 5 QPS 令牌桶节奏


# ---------------------------------------------------------------------------
# worker 执行面假体
# ---------------------------------------------------------------------------


class _FakeJobsRepo:
    """kb_import_jobs 假体（内存行 dict——worker 全部消费面）。"""

    def __init__(self, rows: dict[str, dict[str, Any]] | None = None) -> None:
        self.rows: dict[str, dict[str, Any]] = rows or {}
        self.created: list[dict[str, Any]] = []
        self.transitions: list[tuple[str, str, dict[str, Any]]] = []

    async def load(self, job_id: str) -> dict[str, Any] | None:
        return self.rows.get(job_id)

    async def transition(
        self, job_id: str, *, expect: set[str], to: str, fields: dict[str, Any]
    ) -> bool:
        row = self.rows.get(job_id)
        if row is None or row["status"] not in expect:
            return False
        row.update(fields)
        row["status"] = to
        self.transitions.append((job_id, to, dict(fields)))
        return True

    async def list_requeue_ids(self) -> list[str]:
        return [
            jid
            for jid, row in self.rows.items()
            if row["status"] in ("pending", "running")
        ]

    async def has_active(self) -> bool:
        return any(row["status"] in ("pending", "running") for row in self.rows.values())

    async def create_job(
        self, *, user_id: str, trigger: str, progress: dict[str, int], stats: dict[str, Any]
    ) -> str:
        jid = str(uuid.uuid4())
        self.rows[jid] = {
            "id": jid,
            "user_id": user_id,
            "connector": "feishu",
            "trigger": trigger,
            "status": "pending",
            "cursor": None,
            "progress": dict(progress),
            "failures": [],
            "stats": dict(stats),
        }
        self.created.append({"job_id": jid, "user_id": user_id, "trigger": trigger})
        return jid


class _FakeDocsRepo:
    """kb_documents worker 面假体（本地比对行 + 建行 + 级联删）。"""

    def __init__(
        self,
        local_rows: list[LocalDoc] | None = None,
        *,
        users: list[str] | None = None,
    ) -> None:
        self.local_rows = local_rows or []
        self.created_rows: list[dict[str, Any]] = []
        self.deleted: list[str] = []
        self.feishu_users = users or ([_USER] if local_rows else [])
        self.existing_ids: set[str] = {d.document_id for d in self.local_rows}

    async def list_local_rows(self, user_id: str, *, space_id: str = "") -> list[LocalDoc]:
        # 与真仓储同语义：按 parse_meta.feishu.space_id 过滤（跨空间行不进比对/差集）
        return [d for d in self.local_rows if not space_id or d.space_id == space_id]

    async def list_local_space_ids(self, user_id: str) -> list[str]:
        # 与真仓储同语义：本地飞书行 distinct space_id（D3 trigger 作用域/D8 消失空间原料）
        return sorted({d.space_id for d in self.local_rows if d.space_id})

    async def list_feishu_user_ids(self) -> list[str]:
        return list(self.feishu_users)

    async def create(self, fields: dict[str, Any]) -> str:
        doc_id = str(fields.get("id") or uuid.uuid4())
        self.created_rows.append(dict(fields, id=doc_id))
        self.existing_ids.add(doc_id)
        return doc_id

    async def delete_cascade(self, document_id: str, *, user_id: str = "") -> None:
        self.deleted.append(document_id)
        self.existing_ids.discard(document_id)

    async def exists(self, document_id: str) -> bool:
        return document_id in self.existing_ids


class _FakePipeline:
    def __init__(self) -> None:
        self.enqueued: list[str] = []

    def enqueue(self, doc_id: str) -> None:
        self.enqueued.append(doc_id)


class _FakeEsIndexer:
    def __init__(self) -> None:
        self.deleted: list[tuple[str, str]] = []

    async def delete_document(self, *, kb_doc_id: str, user_id: str) -> None:
        self.deleted.append((kb_doc_id, user_id))


class _FakePurger:
    def __init__(self) -> None:
        self.purged: list[tuple[str, str]] = []

    async def purge(self, *, user_id: str, doc_id: str) -> None:
        self.purged.append((user_id, doc_id))


class _FakeClient:
    """FeishuClient 假体：树遍历 / blocks / 附件下载（调用计数供顺序性断言）。

    多空间加性扩展（默认单空间 sp1 保既有用例零改）：`spaces` 多空间可配；
    `nodes_by_space`/`walk_errors_by_space`/`root_error_spaces`/`walk_raise_spaces`
    供 MW 组按空间定制；`walk_calls` 记录每次 walk 的 space_id（MW-2 done 跳过断言）。
    """

    def __init__(
        self,
        nodes: list[NodeInfo] | None = None,
        *,
        spaces: list[tuple[str, str]] | None = None,
        nodes_by_space: dict[str, list[NodeInfo]] | None = None,
        blocks_by_obj: dict[str, list[Any]] | None = None,
        block_fail_times: int = 0,
        download: bytes | None = b"pdf-bytes",
        download_error: bool = False,
        walk_errors: list[str] | None = None,
        walk_errors_by_space: dict[str, list[str]] | None = None,
        root_error_spaces: frozenset[str] | set[str] = frozenset(),
        walk_raise_spaces: frozenset[str] | set[str] = frozenset(),
        truncated_nodes: int = 0,
        truncated_depth: int = 0,
        sheet_values: dict[str, Any] | None = None,
        sheet_errors: dict[str, Exception] | None = None,
    ) -> None:
        self.nodes = nodes or []
        self.spaces = spaces or [("sp1", "空间")]
        self.nodes_by_space = nodes_by_space or {}
        self.blocks_by_obj = blocks_by_obj or {}
        self.block_fail_times = block_fail_times  # 前 N 次 block 调用失败（瞬态假体）
        self.block_calls: list[str] = []
        self.download_calls: list[str] = []
        self.file_calls: list[str] = []  # download_file 通道（附件正解）
        self.media_calls: list[str] = []  # media 误接哨兵（应为空）
        self.sheet_values = sheet_values or {}  # sheet(30) 回填通道：token → SheetValuesData
        self.sheet_errors = sheet_errors or {}  # token → 分类异常（失败分支）
        self.sheet_calls: list[str] = []
        self._download = download
        self._download_error = download_error
        self._walk_errors = walk_errors or []
        self._walk_errors_by_space = walk_errors_by_space or {}
        self._root_error_spaces = set(root_error_spaces)
        self._walk_raise_spaces = set(walk_raise_spaces)
        self._truncated_nodes = truncated_nodes
        self._truncated_depth = truncated_depth
        self.walk_calls: list[str] = []  # 每空间 walk 调用记录（D5 done 跳过断言）

    async def list_spaces(self) -> list[Any]:
        return [type("S", (), {"space_id": s, "name": n})() for s, n in self.spaces]

    async def walk_space_tree(self, space_id: str, **kw: Any) -> Any:
        self.walk_calls.append(space_id)
        if space_id in self._walk_raise_spaces:
            # 连接层整体抛异常（D7：同走空间级失败分支）
            raise FeishuClientError(f"飞书 API 失败：code=131006 msg=walk raise {space_id}")
        return type(
            "W",
            (),
            {
                "space_id": space_id,
                "nodes": self.nodes_by_space.get(space_id, self.nodes),
                "errors": list(self._walk_errors_by_space.get(space_id, self._walk_errors)),
                "shortcut_count": 0,
                "truncated_nodes": self._truncated_nodes,
                "truncated_depth": self._truncated_depth,
                "root_error": space_id in self._root_error_spaces,
            },
        )()

    async def list_document_blocks(self, document_id: str) -> Any:
        self.block_calls.append(document_id)
        if len(self.block_calls) <= self.block_fail_times:
            raise FeishuClientError("飞书 API 失败：code=23001 msg=blocked")
        return type("BP", (), {"items": self.blocks_by_obj.get(document_id, []), "truncated": False})()

    async def download_file(self, file_token: str, *, max_bytes: int | None = None) -> bytes:
        """云空间文件通道（download_file）——附件下载唯一正解；调用计数供接线断言。

        与真 download_file 同形态：上限封顶读（超限 → TooLarge，不全量入内存）。
        """
        self.file_calls.append(file_token)
        self.download_calls.append(file_token)
        if self._download_error:
            raise FeishuClientError("飞书 API 失败：code=23001 msg=download")
        assert self._download is not None
        if max_bytes is not None and len(self._download) > max_bytes:
            raise FeishuAttachmentTooLargeError(
                f"下载内容超过大小上限（{max_bytes} 字节）——流式读取提前终止"
            )
        return self._download

    async def download_media(self, file_token: str, *, max_bytes: int | None = None) -> bytes:
        """误接通道哨兵：media.download 对云空间文件恒 403（2026-11-25 探针实证）——
        worker 附件下载 / 兜底 hash 必须走 download_file，走错即红。"""
        self.media_calls.append(file_token)
        raise AssertionError(
            "附件下载须走 download_file（云空间文件通道）；media.download 已证伪 403"
        )

    async def fetch_sheet_values(self, sheet_token: str) -> Any:
        """sheet(30) 回填通道假体（§1.18 v1.20——真形态 SheetValuesData / 分类异常）。"""
        self.sheet_calls.append(sheet_token)
        err = self.sheet_errors.get(sheet_token)
        if err is not None:
            raise err
        return self.sheet_values[sheet_token]


def _node(
    token: str,
    *,
    obj_type: str = "docx",
    parent: str = "",
    title: str | None = None,
    node_type: str = "",
    obj_token: str | None = None,
    has_child: bool = False,
    edit: int | None = 100,
) -> NodeInfo:
    return NodeInfo(
        node_token=token,
        obj_token=obj_token or f"obj-{token}",
        obj_type=obj_type,
        parent_node_token=parent,
        node_type=node_type,
        has_child=has_child,
        title=title or f"文档 {token}",
        obj_edit_time=edit,
    )


# --- SDK blocks 假体（对齐 test_kb_feishu_mapper 形态——page 根 + 文本块） ---


def _sdk_page(children: list[str]) -> Any:
    return type(
        "B",
        (),
        {"block_id": "page1", "parent_id": "", "children": children, "block_type": 1},
    )()


def _sdk_text(bid: str, content: str, parent: str) -> Any:
    run = type("R", (), {"content": content, "text_element_style": None})()
    elem = type("El", (), {"text_run": run, "mention_doc": None})()
    payload = type("T", (), {"elements": [elem], "style": None})()
    return type(
        "B",
        (),
        {
            "block_id": bid,
            "parent_id": parent,
            "children": [],
            "block_type": 2,
            "text": payload,
        },
    )()


def _docx_blocks(obj_token: str, count: int = 2) -> list[Any]:
    root_children = [f"b{i}" for i in range(count)]
    blocks = [_sdk_page(root_children)]
    blocks.extend(_sdk_text(f"b{i}", f"段落{i}", "page1") for i in range(count))
    return blocks


def _pending_job(job_id: str = "job-1") -> dict[str, Any]:
    return {
        "id": job_id,
        "user_id": _USER,
        "connector": "feishu",
        "trigger": "manual",
        "status": "pending",
        "cursor": None,
        "progress": {},
        "failures": [],
        "stats": None,
        "started_at": None,
        "finished_at": None,
    }


def _make_worker(
    jobs: _FakeJobsRepo,
    docs: _FakeDocsRepo,
    client: _FakeClient,
    *,
    pipeline: _FakePipeline | None = None,
    es_indexer: _FakeEsIndexer | None = None,
    purger: _FakePurger | None = None,
    bucket: TokenBucket | None = None,
    spec: dict[str, Any] | None = None,
) -> FeishuImportWorker:
    return FeishuImportWorker(
        jobs=jobs,  # type: ignore[arg-type]
        docs=docs,  # type: ignore[arg-type]
        client_provider=lambda: client,
        pipeline=pipeline or _FakePipeline(),  # type: ignore[arg-type]
        spec_payload_provider=lambda: spec if spec is not None else {},
        minio_client=lambda: None,
        purger=purger or _FakePurger(),
        es_indexer=es_indexer,
        bucket=bucket or TokenBucket(min_interval_s=0.0),
    )


# ---------------------------------------------------------------------------
# worker 执行面：docx 直读 / 附件 / skip 字面 / 恒等式 / 断点 / 重试 / 级联
# ---------------------------------------------------------------------------


async def test_process_job_docx_happy_path_counts_and_enqueues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """docx 直读主线：建行（doc_type=docx/status=chunking/parser=feishu_blocks/
    catalog 列物化）→ 流水线入队 → imported+1（G10 计数时点=行建成进流水线即计）。"""
    client = _FakeClient(
        [_node("t1", title="导入文档")],
        blocks_by_obj={"obj-t1": _docx_blocks("obj-t1")},
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    row = jobs.rows["job-1"]
    assert row["status"] == "completed"
    progress = row["progress"]
    assert progress == {
        "total_docs": 1,
        "processed_docs": 1,
        "imported_docs": 1,
        "failed_docs": 0,
        "skipped_docs": 0,
    }  # 恒等式 processed=imported+failed+skipped
    assert pipeline.enqueued == [docs.created_rows[0]["id"]]
    created = docs.created_rows[0]
    assert created["doc_type"] == "docx"
    assert created["status"] == "chunking"  # SDK 直读：IR 已落桶，直接进切分段
    assert created["parse_meta"]["parser"] == "feishu_blocks"
    assert created["parse_meta"]["feishu"]["node_token"] == "t1"
    assert created["catalog_path"] == "导入文档"  # C9=(a)：顶层=自身标题（「/」串）
    assert created["catalog_ids"] == []


async def test_process_job_mindnote_slides_skip_literals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """mindnote/slides：每单元 skipped+1 + failures 条目（category=unsupported_type，
    message「<obj_type> 无读取 API，已跳过」、document_id=null——api.md §4.9 钉注）。"""
    client = _FakeClient(
        [
            _node("mn", obj_type="mindnote", title="调研 mindnote"),
            _node("sl", obj_type="slides", title="汇报 slides"),
        ]
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    row = jobs.rows["job-1"]
    assert row["progress"] == {
        "total_docs": 2,
        "processed_docs": 2,
        "imported_docs": 0,
        "failed_docs": 0,
        "skipped_docs": 2,
    }
    assert row["failures"] == [
        {
            "title": "调研 mindnote",
            "category": "unsupported_type",
            "message": "mindnote 无读取 API，已跳过",
            "document_id": None,
        },
        {
            "title": "汇报 slides",
            "category": "unsupported_type",
            "message": "slides 无读取 API，已跳过",
            "document_id": None,
        },
    ]
    assert docs.created_rows == [] and pipeline.enqueued == []


async def test_process_job_sheet_bitable_literal_differs_from_no_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """sheet/bitable：category 同 unsupported_type 但 message=「本期未实装读取通道」
    字面（与「无读取 API」区分——C8=(a)）。"""
    client = _FakeClient(
        [
            _node("sh", obj_type="sheet", title="数据表"),
            _node("bt", obj_type="bitable", title="多维表"),
        ]
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    messages = [f["message"] for f in jobs.rows["job-1"]["failures"]]
    assert messages == ["本期未实装读取通道", "本期未实装读取通道"]
    assert all(f["category"] == "unsupported_type" for f in jobs.rows["job-1"]["failures"])


async def test_process_job_mindnote_subtree_units_counted_individually(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """子树逐一计入：mindnote 根 + 其子树内各文档单元逐一 skipped+1（api.md §4.9）。"""
    client = _FakeClient(
        [
            _node("mn", obj_type="mindnote", title="画板根", has_child=True),
            _node("child", obj_type="mindnote", parent="mn", title="画板子"),
        ]
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    progress = jobs.rows["job-1"]["progress"]
    assert progress["total_docs"] == 2 and progress["skipped_docs"] == 2
    assert len(jobs.rows["job-1"]["failures"]) == 2


async def test_process_job_shortcut_not_counted_not_traced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """shortcut 不计文档单元不进五数（G13）——零 skipped 零 failures。"""
    client = _FakeClient([_node("sc", node_type="shortcut", title="快捷方式")])
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    progress = jobs.rows["job-1"]["progress"]
    assert progress["total_docs"] == 0 and progress["processed_docs"] == 0
    assert jobs.rows["job-1"]["failures"] == []
    assert jobs.rows["job-1"]["status"] == "completed"


async def test_process_job_unchanged_unit_skipped_out_of_five_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """⑤ 未变更 → 不计 total_docs：本地行一致（catalog_path/obj_edit_time 均同）→
    五数全 0、零 failures、零建行——判定序⑤出口。"""
    client = _FakeClient([_node("t1", title="导入文档", edit=100)])
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    async def _pull(unit: RemoteUnit, **_: Any) -> str:  # pragma: no cover —— B5 反例：不应触达
        raise AssertionError("content_hash 兜底不应被触达（obj_edit_time 正常）")

    monkeypatch.setattr(worker, "_pull_content_hash", _pull)
    docs.local_rows = [
        LocalDoc(
            document_id="11111111-1111-4111-8111-111111111111",
            node_token="t1",
            obj_edit_time=100,
            catalog_path="导入文档",
            content_hash="a" * 64,
            space_id="sp1",  # P1 space 过滤：与目标空间一致才进比对
        )
    ]

    await worker.process_job("job-1")

    progress = jobs.rows["job-1"]["progress"]
    assert progress == {
        "total_docs": 0,
        "processed_docs": 0,
        "imported_docs": 0,
        "failed_docs": 0,
        "skipped_docs": 0,
    }
    assert client.block_calls == []  # 未变更零物理拉取
    assert docs.created_rows == []


async def test_process_job_reimport_cascades_then_rebuilds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重导=整文档单元替换：obj_edit_time 变大 → §4.5 同款三存储级联先删（pg 行删/
    ES seam 删除/MinIO 前缀清理）后重建（新行 + 流水线入队）——真 ES 腿挂 B18。"""
    client = _FakeClient(
        [_node("t1", title="导入文档", edit=200)],
        blocks_by_obj={"obj-t1": _docx_blocks("obj-t1")},
    )
    old_row = LocalDoc(
        document_id="22222222-2222-4222-8222-222222222222",
        node_token="t1",
        obj_edit_time=100,
        catalog_path="导入文档",
        content_hash="a" * 64,
        space_id="sp1",
        title="导入文档",
    )
    docs = _FakeDocsRepo([old_row])
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    es_indexer, purger = _FakeEsIndexer(), _FakePurger()
    worker = _make_worker(
        jobs, docs, client, pipeline=pipeline, es_indexer=es_indexer, purger=purger
    )

    await worker.process_job("job-1")

    assert es_indexer.deleted == [("22222222-2222-4222-8222-222222222222", _USER)]
    assert docs.deleted == ["22222222-2222-4222-8222-222222222222"]
    assert purger.purged == [(_USER, "22222222-2222-4222-8222-222222222222")]
    assert len(docs.created_rows) == 1  # 重建新行
    assert pipeline.enqueued == [docs.created_rows[0]["id"]]
    assert jobs.rows["job-1"]["progress"]["imported_docs"] == 1


async def test_process_job_block_fetch_retries_then_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """失败分类清单重试：block_fetch_failed 为瞬态类——首试+2 重试全败 → failed+1 +
    failures 条目（四键，document_id=null）。"""
    client = _FakeClient([_node("t1", title="导入文档")], block_fail_times=999)  # 恒失败
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    assert client.block_calls == ["obj-t1"] * UNIT_MAX_ATTEMPTS  # 1 首试 + 2 重试
    progress = jobs.rows["job-1"]["progress"]
    assert progress["failed_docs"] == 1 and progress["processed_docs"] == 1
    (entry,) = jobs.rows["job-1"]["failures"]
    assert set(entry) == {"title", "category", "message", "document_id"}
    assert entry["category"] == "block_fetch_failed"
    assert entry["document_id"] is None


async def test_process_job_block_fetch_recovers_on_second_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """瞬态失败重试成功路径：首试失败 → 重试拉到 blocks → imported+1（零 failures）。"""
    client = _FakeClient(
        [_node("t1", title="导入文档")],
        blocks_by_obj={"obj-t1": _docx_blocks("obj-t1")},
        block_fail_times=1,  # 第 1 次失败、第 2 次起恢复
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    assert len(client.block_calls) == 2
    assert jobs.rows["job-1"]["progress"]["imported_docs"] == 1
    assert jobs.rows["job-1"]["failures"] == []


async def test_process_job_attachment_whitelist_and_size_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """附件白名单（pdf/md/txt/docx）+ 20MB：白名单外先拒（零下载）；超限进失败清单
    category=attachment_unsupported（api.md §4.7 钉注）。"""
    client = _FakeClient(
        [_node("f1", obj_type="file", title="归档.zip"), _node("f2", obj_type="file", title="大文件.pdf")],
        download=b"\0" * (20 * 1024 * 1024 + 1),
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    assert client.download_calls == ["obj-f2"]  # zip 白名单外：先拒零下载
    progress = jobs.rows["job-1"]["progress"]
    assert progress["failed_docs"] == 2
    assert [f["category"] for f in jobs.rows["job-1"]["failures"]] == [
        "attachment_unsupported",
        "attachment_unsupported",
    ]
    assert all(f["document_id"] is None for f in jobs.rows["job-1"]["failures"])


async def test_process_job_attachment_success_imports_via_pending_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """附件成功：下载 → 建行 pending（doc_type=ext、走归一化管线）→ imported+1。"""
    client = _FakeClient([_node("f1", obj_type="file", title="手册.pdf")], download=b"%PDF-1.4")
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    created = docs.created_rows[0]
    assert created["doc_type"] == "pdf"
    assert created["status"] == "pending"  # 附件走原件归一化管线（normalizing 起步）
    assert created["parse_meta"]["feishu"]["node_token"] == "f1"
    assert pipeline.enqueued == [created["id"]]
    assert jobs.rows["job-1"]["progress"]["imported_docs"] == 1


async def test_process_job_attachment_download_failure_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient(
        [_node("f1", obj_type="file", title="手册.pdf")], download_error=True
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    assert client.download_calls == ["obj-f1"] * UNIT_MAX_ATTEMPTS
    assert jobs.rows["job-1"]["failures"][0]["category"] == "attachment_download_failed"


async def test_attachment_download_uses_file_channel_not_media(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """通道接线断言：附件下载走 download_file（云空间文件通道）——media.download 对
    wiki file 节点恒 403（2026-11-25 探针三通道对照实证，145 份 PDF 全败的根因）。"""
    client = _FakeClient([_node("f1", obj_type="file", title="手册.pdf")], download=b"%PDF-1.7")
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    assert client.file_calls == ["obj-f1"]
    assert client.media_calls == []  # 误接通道零调用
    assert jobs.rows["job-1"]["progress"]["imported_docs"] == 1


async def test_process_job_resume_from_cursor_skips_processed_units(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """断点游标续跑（data-model §1.17 + 多空间 D5 新 cursor 形态）：cursor.
    spaces[sp1]=1 → 首单元零重复拉取，进度自游标续算（total_docs 快照保留、
    已推进数保留）；终态该空间进 done_spaces。"""
    client = _FakeClient(
        [_node("t1", title="文档一"), _node("t2", title="文档二")],
        blocks_by_obj={"obj-t2": _docx_blocks("obj-t2")},
    )
    job = _pending_job()
    job.update(
        status="running",
        cursor={"spaces": {"sp1": 1}, "done_spaces": []},
        progress={
            "total_docs": 2,
            "processed_docs": 1,
            "imported_docs": 1,
            "failed_docs": 0,
            "skipped_docs": 0,
        },
        failures=[],
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": job}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    assert client.block_calls == ["obj-t2"]  # t1 已推进段零重复拉取
    progress = jobs.rows["job-1"]["progress"]
    assert progress["imported_docs"] == 2 and progress["processed_docs"] == 2
    assert progress["total_docs"] == 2  # 快照保留（续跑不重 derive）
    assert jobs.rows["job-1"]["cursor"]["spaces"]["sp1"] == 2
    assert jobs.rows["job-1"]["cursor"]["done_spaces"] == ["sp1"]  # D5 空间完成标记


async def test_process_job_delete_skipped_when_remote_empty_but_local_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 完成性门（保守臂）：远端零文档单元而本地非空 → 「远端状态未知」不判
    「远端已删除」——删除段整段跳过（零级联、零 deleted_docs、任务仍 completed）。
    真正清空的空间走手动 §4.5 删除，diff 永不承担全删动作。"""
    client = _FakeClient([])
    gone_row = LocalDoc(
        document_id="33333333-3333-4333-8333-333333333333",
        node_token="gone",
        obj_edit_time=1,
        catalog_path="旧文档",
        content_hash=None,
        space_id="sp1",
        title="旧文档",
    )
    docs = _FakeDocsRepo([gone_row])
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    es_indexer, purger = _FakeEsIndexer(), _FakePurger()
    worker = _make_worker(
        jobs, docs, client, pipeline=pipeline, es_indexer=es_indexer, purger=purger
    )

    await worker.process_job("job-1")

    row = jobs.rows["job-1"]
    assert row["progress"] == {
        "total_docs": 0,
        "processed_docs": 0,
        "imported_docs": 0,
        "failed_docs": 0,
        "skipped_docs": 0,
    }
    assert row["status"] == "completed"
    assert "deleted_docs" not in (row["stats"] or {})  # 零删除计数
    assert docs.deleted == []  # 完成性门：零级联
    assert es_indexer.deleted == [] and purger.purged == []


async def test_process_job_deletion_runs_for_partial_remote_subset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 完成性门（正臂）：远端 walk 返回非空文档单元集且遍历完整 → 差集真实
    可信——仅删除场景照常建删（五数 0、stats.deleted_docs 承载、级联三面触达）。"""
    keep_row = LocalDoc(
        document_id="44444444-4444-4444-8444-444444444444",
        node_token="keep",
        obj_edit_time=100,
        catalog_path="保留文档",
        content_hash="a" * 64,
        space_id="sp1",
        title="保留文档",
    )
    gone_row = LocalDoc(
        document_id="33333333-3333-4333-8333-333333333333",
        node_token="gone",
        obj_edit_time=1,
        catalog_path="旧文档",
        content_hash=None,
        space_id="sp1",
        title="旧文档",
    )
    docs = _FakeDocsRepo([keep_row, gone_row])
    # 远端仅剩 keep（与本地全同 → 判定序⑤ unchanged 不进计划）；gone 差集可信
    client = _FakeClient([_node("keep", title="保留文档", edit=100)])
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    es_indexer, purger = _FakeEsIndexer(), _FakePurger()
    worker = _make_worker(
        jobs, docs, client, pipeline=pipeline, es_indexer=es_indexer, purger=purger
    )

    await worker.process_job("job-1")

    row = jobs.rows["job-1"]
    assert row["progress"]["total_docs"] == 0  # keep unchanged 不计 total_docs
    assert row["stats"]["deleted_docs"] == 1  # 仅删除照常执行（完成性门正臂）
    assert docs.deleted == ["33333333-3333-4333-8333-333333333333"]
    assert es_indexer.deleted == [("33333333-3333-4333-8333-333333333333", _USER)]
    assert purger.purged == [(_USER, "33333333-3333-4333-8333-333333333333")]


async def test_process_job_deletion_skipped_when_walk_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 完成性门（walk.errors）：子树遍历失败 → 差集不可信（缺席≠已删除）——
    删除段跳过留待下次完整 walk（api.md §4.7 C5=(a) 只授权删「远端已不存在」）。"""
    keep_row = LocalDoc(
        document_id="44444444-4444-4444-8444-444444444444",
        node_token="keep",
        obj_edit_time=100,
        catalog_path="保留文档",
        content_hash="a" * 64,
        space_id="sp1",
        title="保留文档",
    )
    gone_row = LocalDoc(
        document_id="33333333-3333-4333-8333-333333333333",
        node_token="gone",
        obj_edit_time=1,
        catalog_path="旧文档",
        content_hash=None,
        space_id="sp1",
        title="旧文档",
    )
    docs = _FakeDocsRepo([keep_row, gone_row])
    # keep 在远端、gone 不在（差集名义非空）——但 walk 带子树失败 → 状态未知
    client = _FakeClient(
        [_node("keep", title="保留文档", edit=100)],
        walk_errors=["depth2 parent=tokX → 飞书 API 失败：code=99991679 msg=forbidden"],
    )
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    es_indexer, purger = _FakeEsIndexer(), _FakePurger()
    worker = _make_worker(
        jobs, docs, client, pipeline=pipeline, es_indexer=es_indexer, purger=purger
    )

    await worker.process_job("job-1")

    row = jobs.rows["job-1"]
    assert row["status"] == "completed"
    assert "deleted_docs" not in (row["stats"] or {})
    assert docs.deleted == [] and es_indexer.deleted == [] and purger.purged == []


async def test_process_job_deletion_skipped_when_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 完成性门（截断）：max_depth/max_nodes 截断 → units 缺席不等于已删除。"""
    keep_row = LocalDoc(
        document_id="44444444-4444-4444-8444-444444444444",
        node_token="keep",
        obj_edit_time=100,
        catalog_path="保留文档",
        content_hash="a" * 64,
        space_id="sp1",
        title="保留文档",
    )
    gone_row = LocalDoc(
        document_id="33333333-3333-4333-8333-333333333333",
        node_token="gone",
        obj_edit_time=1,
        catalog_path="旧文档",
        content_hash=None,
        space_id="sp1",
        title="旧文档",
    )
    docs = _FakeDocsRepo([keep_row, gone_row])
    client = _FakeClient(
        [_node("keep", title="保留文档", edit=100)], truncated_nodes=3
    )
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    es_indexer, purger = _FakeEsIndexer(), _FakePurger()
    worker = _make_worker(
        jobs, docs, client, pipeline=pipeline, es_indexer=es_indexer, purger=purger
    )

    await worker.process_job("job-1")

    row = jobs.rows["job-1"]
    assert row["status"] == "completed"
    assert "deleted_docs" not in (row["stats"] or {})
    assert docs.deleted == []


async def test_process_job_local_rows_filtered_by_space_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1 space 过滤：parse_meta.feishu.space_id 不匹配目标空间的本地行既不进
    判定序比对也不进差集——空间绑定错配不触发跨空间全删。"""
    same_space = LocalDoc(
        document_id="44444444-4444-4444-8444-444444444444",
        node_token="keep",
        obj_edit_time=100,
        catalog_path="保留文档",
        content_hash="a" * 64,
        space_id="sp1",
        title="保留文档",
    )
    other_space = LocalDoc(
        document_id="55555555-5555-4555-8555-555555555555",
        node_token="alien",
        obj_edit_time=1,
        catalog_path="他空间文档",
        content_hash=None,
        space_id="sp-other",
        title="他空间文档",
    )
    docs = _FakeDocsRepo([same_space, other_space])
    client = _FakeClient([_node("keep", title="保留文档", edit=100)])
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    es_indexer, purger = _FakeEsIndexer(), _FakePurger()
    worker = _make_worker(
        jobs, docs, client, pipeline=pipeline, es_indexer=es_indexer, purger=purger
    )

    await worker.process_job("job-1")

    assert docs.deleted == []  # 他空间行不进差集（未被误删）
    assert jobs.rows["job-1"]["stats"] == {} or "deleted_docs" not in (
        jobs.rows["job-1"]["stats"] or {}
    )


async def test_process_job_credentials_missing_fails_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """凭据缺失 → 任务行 failed（500001 语义面在端点前置；运行期兜底同样收口）。"""
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = FeishuImportWorker(
        jobs=jobs,  # type: ignore[arg-type]
        docs=docs,  # type: ignore[arg-type]
        client_provider=lambda: (_ for _ in ()).throw(FeishuClientError("凭据未配置")),
        pipeline=pipeline,  # type: ignore[arg-type]
        spec_payload_provider=lambda: {},
        minio_client=lambda: None,
        purger=_FakePurger(),
        bucket=TokenBucket(min_interval_s=0.0),
    )

    outcome = await worker.process_job("job-1")

    assert outcome == "failed"
    assert jobs.rows["job-1"]["status"] == "failed"
    assert jobs.rows["job-1"]["finished_at"] is not None


async def test_process_job_walk_errors_traced_as_permission_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """子树遍历失败留痕（不中断整树）→ failures 条目 category=permission_denied；
    P3 归一化面：failures 只存固定短语+错误码——原始异常文本（含 parent token 等内部
    标识）仅落服务端日志，不经 §4.9 端点外泄。"""
    client = _FakeClient([_node("t1")])

    async def _walk(space_id: str, **kw: Any) -> Any:
        return type(
            "W",
            (),
            {
                "space_id": space_id,
                "nodes": client.nodes,
                "errors": ["depth2 parent=tokX → 飞书 API 失败：code=99991679 msg=forbidden"],
                "shortcut_count": 0,
                "truncated_nodes": 0,
                "truncated_depth": 0,
                "root_error": False,  # 子树失败非根层失败（D7：导入照常、删除门兜住）
            },
        )()

    monkeypatch.setattr(client, "walk_space_tree", _walk)
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    (entry,) = jobs.rows["job-1"]["failures"]
    assert entry["category"] == CATEGORY_PERMISSION_DENIED
    assert "tokX" not in str(entry)  # 内部标识不外泄（P3）
    assert "forbidden" not in str(entry)  # 原始异常文本不外泄（P3）
    assert "99991679" in entry["message"]  # 归一短语+错误码可诊断


async def test_process_job_terminal_row_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = _FakeJobsRepo({"job-1": dict(_pending_job(), status="completed")})
    docs, pipeline = _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, _FakeClient([]), pipeline=pipeline)

    assert await worker.process_job("job-1") == "completed"
    assert jobs.transitions == []  # 终态幂等直返
    assert await worker.process_job("missing") == "gone"


# ---------------------------------------------------------------------------
# 定时全量 diff（scheduled_sync_once——C4=(a)+G7：进行中不建行/零变更不建行/仅删除建行）
# ---------------------------------------------------------------------------


def _run_sync(
    jobs: _FakeJobsRepo,
    docs: _FakeDocsRepo,
    client: _FakeClient | Exception,
    *,
    enqueue: list[str] | None = None,
) -> int:
    seen = enqueue if enqueue is not None else []

    def _provider() -> Any:
        if isinstance(client, Exception):
            raise client
        return client

    def _enqueue(job_id: str) -> None:  # 与 worker.enqueue 同形态（同步入队）
        seen.append(job_id)

    return asyncio.run(
        scheduled_sync_once(
            jobs=jobs,  # type: ignore[arg-type]
            docs=docs,  # type: ignore[arg-type]
            client_provider=_provider,
            enqueue=_enqueue,
        )
    )


def test_scheduled_sync_skips_when_active_job_exists() -> None:
    """触发时已有 pending/running 任务 → 本轮跳过不建行（G7）。"""
    jobs = _FakeJobsRepo({"busy": dict(_pending_job(), status="running")})
    docs = _FakeDocsRepo(users=[_USER])
    created = _run_sync(jobs, docs, _FakeClient([_node("t1")]))
    assert created == 0 and jobs.created == []


def test_scheduled_sync_no_row_when_zero_change_and_no_deletion() -> None:
    """diff 零变更且无删除 → 不建行（仅日志）。"""
    docs = _FakeDocsRepo(
        [LocalDoc(document_id=str(uuid.uuid4()), node_token="t1", obj_edit_time=100,
                  catalog_path="文档 t1", content_hash=None, space_id="sp1")],
        users=[_USER],
    )
    jobs = _FakeJobsRepo()
    created = _run_sync(jobs, docs, _FakeClient([_node("t1", title="文档 t1", edit=100)]))
    assert created == 0 and jobs.created == []


def test_scheduled_sync_creates_row_for_import_changes() -> None:
    docs = _FakeDocsRepo(
        [LocalDoc(document_id=str(uuid.uuid4()), node_token="t1", obj_edit_time=100,
                  catalog_path="文档 t1", content_hash=None, space_id="sp1")],
        users=[_USER],
    )
    jobs = _FakeJobsRepo()
    enqueue: list[str] = []
    created = _run_sync(
        jobs, docs, _FakeClient([_node("t1", title="文档 t1", edit=200)]), enqueue=enqueue
    )
    assert created == 1
    (entry,) = jobs.created
    assert entry["trigger"] == "scheduled"
    row = jobs.rows[entry["job_id"]]
    assert row["progress"] == {  # 五数执行期才推进——建行时为零值
        "total_docs": 0,
        "processed_docs": 0,
        "imported_docs": 0,
        "failed_docs": 0,
        "skipped_docs": 0,
    }
    assert enqueue == [entry["job_id"]]


def test_scheduled_sync_creates_row_for_deletions_only() -> None:
    """仅删除（C5 差集非空）也建行（轻审 P2 钉明）：trigger=scheduled、建行五数为 0；
    P1 完成性门正臂——远端 walk 非空且完整（keep 与本地一致不变更），差集真实可信。"""
    docs = _FakeDocsRepo(
        [LocalDoc(document_id=str(uuid.uuid4()), node_token="keep", obj_edit_time=100,
                  catalog_path="保留文档", content_hash="a" * 64, space_id="sp1"),
         LocalDoc(document_id=str(uuid.uuid4()), node_token="gone", obj_edit_time=1,
                  catalog_path="旧文档", content_hash=None, space_id="sp1")],
        users=[_USER],
    )
    jobs = _FakeJobsRepo()
    enqueue: list[str] = []
    created = _run_sync(
        jobs, docs, _FakeClient([_node("keep", title="保留文档", edit=100)]), enqueue=enqueue
    )
    assert created == 1
    assert jobs.created[0]["trigger"] == "scheduled"
    assert enqueue == [jobs.created[0]["job_id"]]


def test_scheduled_sync_skips_round_when_walk_incomplete() -> None:
    """P1 完成性门（定时侧）：walk 带子树失败/截断 → 远端状态未知 → 本轮零建行
    （plan.meaningful 因差集为真也不建——不执行「未知即删」）。"""
    docs = _FakeDocsRepo(
        [LocalDoc(document_id=str(uuid.uuid4()), node_token="gone", obj_edit_time=1,
                  catalog_path="旧文档", content_hash=None, space_id="sp1")],
        users=[_USER],
    )
    jobs = _FakeJobsRepo()
    client = _FakeClient(
        [_node("keep", title="保留文档")],
        walk_errors=["depth2 parent=tokX → 飞书 API 失败：code=99991679 msg=forbidden"],
    )
    assert _run_sync(jobs, docs, client) == 0
    assert jobs.created == []

    jobs2 = _FakeJobsRepo()
    truncated = _FakeClient([_node("keep", title="保留文档")], truncated_nodes=2)
    assert _run_sync(jobs2, docs, truncated) == 0
    assert jobs2.created == []


def test_scheduled_sync_skips_round_when_remote_empty_but_local_present() -> None:
    """P1 完成性门（定时侧保守臂）：远端零文档单元而本地非空 → 不建行
    （「空响应」不判「已清空」——真清空走手动 §4.5）。"""
    docs = _FakeDocsRepo(
        [LocalDoc(document_id=str(uuid.uuid4()), node_token="gone", obj_edit_time=1,
                  catalog_path="旧文档", content_hash=None, space_id="sp1")],
        users=[_USER],
    )
    jobs = _FakeJobsRepo()
    assert _run_sync(jobs, docs, _FakeClient([])) == 0
    assert jobs.created == []


def test_scheduled_sync_no_users_no_row() -> None:
    """无飞书来源文档用户 → 零建行（定时 diff 只服务存量导入用户）。"""
    jobs, docs = _FakeJobsRepo(), _FakeDocsRepo(users=[])
    assert _run_sync(jobs, docs, _FakeClient([_node("t1")])) == 0


def test_scheduled_sync_client_failure_does_not_raise() -> None:
    """凭据/客户端失败 → 本轮放弃零建行零抛出（cron 循环口径：失败不中断周期）。"""
    jobs, docs = _FakeJobsRepo(), _FakeDocsRepo(users=[_USER])
    assert _run_sync(jobs, docs, FeishuClientError("凭据未配置")) == 0
    assert jobs.created == []


async def test_worker_start_enqueues_requeue_rows_and_consumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G5 启动消费端（data-model §1.17 :534 / §4 :608——B20 验收断言）：start()
    将 status IN (pending,running) 任务行实际重入队，worker 消费至终态续跑。"""
    client = _FakeClient(
        [_node("t1", title="文档一")],
        blocks_by_obj={"obj-t1": _docx_blocks("obj-t1")},
    )
    rows = {
        "job-p": dict(_pending_job("job-p")),  # pending=已建未启动也须恢复（§1.17）
        "job-r": dict(_pending_job("job-r"), status="running"),
    }
    jobs = _FakeJobsRepo(rows)
    worker = _make_worker(jobs, _FakeDocsRepo(), client)

    await worker.start()
    await asyncio.wait_for(worker.queue.join(), timeout=5)
    await worker.stop()

    assert rows["job-p"]["status"] == "completed"
    assert rows["job-r"]["status"] == "completed"  # 断点游标续跑（running 行不重置）


def test_scheduled_sync_step4_conservative_creates_row_without_content_pull() -> None:
    """④ 单元在定时判定侧保守视为候选（不重拉内容）——建行交给 worker 执行期精确
    判定（content_hash 比对在执行期完成）。"""
    docs = _FakeDocsRepo(
        [LocalDoc(document_id=str(uuid.uuid4()), node_token="t1", obj_edit_time=100,
                  catalog_path="文档 t1", content_hash="a" * 64, space_id="sp1")],
        users=[_USER],
    )
    jobs = _FakeJobsRepo()
    client = _FakeClient([_node("t1", title="文档 t1", edit=None)])
    assert _run_sync(jobs, docs, client) == 1
    assert client.block_calls == []  # 判定侧零内容拉取


# ---------------------------------------------------------------------------
# 多空间同步（D1~D11 定案——单任务多空间两阶段；GWT 见测试面清单 §3.2）
# ---------------------------------------------------------------------------

_SPACES_AB = [("sp-a", "空间A"), ("sp-b", "空间B")]


def _gone_local(token: str, *, space_id: str, document_id: str | None = None) -> LocalDoc:
    return LocalDoc(
        document_id=document_id or str(uuid.uuid5(uuid.NAMESPACE_URL, token)),
        node_token=token,
        obj_edit_time=1,
        catalog_path="旧文档",
        content_hash=None,
        space_id=space_id,
        title="旧文档",
    )


async def test_process_job_multi_space_aggregated_five_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MW-1 双空间聚合五数 + total 快照（D2 两阶段）：阶段一全量 walk 出各空间
    plan → total_docs 一次写定（首个 running transition 已含双空间总数，不随执行
    跳增）；阶段二逐空间执行聚合五数。"""
    client = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-a": [_node("a1", title="甲文档")],
            "sp-b": [_node("b1", title="乙文档")],
        },
        blocks_by_obj={"obj-a1": _docx_blocks("obj-a1"), "obj-b1": _docx_blocks("obj-b1")},
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    # 阶段一落列（transitions[0]=pending→running；[1]=阶段一快照）已含双空间 total
    phase1_fields = jobs.transitions[1][2]
    assert phase1_fields["progress"]["total_docs"] == 2
    progress = jobs.rows["job-1"]["progress"]
    assert progress == {
        "total_docs": 2,
        "processed_docs": 2,
        "imported_docs": 2,
        "failed_docs": 0,
        "skipped_docs": 0,
    }  # 跨空间聚合 + 恒等式
    assert sorted(jobs.rows["job-1"]["cursor"]["done_spaces"]) == ["sp-a", "sp-b"]
    assert {e["space_id"] for e in jobs.rows["job-1"]["stats"]["spaces"]} == {"sp-a", "sp-b"}


async def test_process_job_multi_space_per_space_cursor_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MW-2 per-space 游标续跑（D5）：A 已 done（done_spaces 标记）→ 续跑跳过
    重 walk/判定/删除；B 断点第二单元自游标续算（首单元零重复拉取）；total 快照
    保留不缩水。"""
    client = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-a": [_node("a1", title="甲一"), _node("a2", title="甲二")],
            "sp-b": [_node("b1", title="乙一"), _node("b2", title="乙二")],
        },
        blocks_by_obj={
            "obj-b2": _docx_blocks("obj-b2"),
        },
    )
    job = _pending_job()
    job.update(
        status="running",
        cursor={"spaces": {"sp-a": 2, "sp-b": 1}, "done_spaces": ["sp-a"]},
        progress={
            "total_docs": 4,
            "processed_docs": 3,
            "imported_docs": 3,
            "failed_docs": 0,
            "skipped_docs": 0,
        },
        failures=[],
        stats={"spaces": [
            {"space_id": "sp-a", "name": "空间A", "total": 2, "imported": 2,
             "failed": 0, "skipped": 0, "deleted": 0},
        ]},
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": job}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    assert client.walk_calls == ["sp-b"]  # A done 跳过重 walk（防整文件重拉）
    assert client.block_calls == ["obj-b2"]  # B 首单元已推进段零重复拉取
    progress = jobs.rows["job-1"]["progress"]
    assert progress["total_docs"] == 4  # 快照保留（A done 不参与重 derive）
    assert progress["processed_docs"] == 4 and progress["imported_docs"] == 4
    cursor = jobs.rows["job-1"]["cursor"]
    assert cursor["spaces"]["sp-b"] == 2
    assert sorted(cursor["done_spaces"]) == ["sp-a", "sp-b"]
    space_ids = {e["space_id"] for e in jobs.rows["job-1"]["stats"]["spaces"]}
    assert space_ids == {"sp-a", "sp-b"}  # A 条目保留、B 条目落列


async def test_process_job_space_level_failure_walk_failed_entry_others_proceed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MW-3 空间级失败（D7）：A root_error / A walk 整体抛（连接层）→ failures
    一条 space_walk_failed 条目（title=知识空间 <name>、message 带错误码、
    document_id=null）+ A 零导入零删除不落 done；B 照常导入；终态 completed
    （全部可达空间处理完即 completed——空间级失败进 failures 不置 failed）。"""

    async def _run(root_error_arm: bool) -> dict[str, Any]:
        if root_error_arm:
            client = _FakeClient(
                spaces=_SPACES_AB,
                nodes_by_space={
                    "sp-a": [_node("a1", title="甲文档")],
                    "sp-b": [_node("b1", title="乙文档")],
                },
                root_error_spaces={"sp-a"},
                walk_errors_by_space={
                    "sp-a": ["depth1 parent=<root> → 飞书 API 失败：code=131006 msg=denied"],
                },
                blocks_by_obj={"obj-b1": _docx_blocks("obj-b1")},
            )
        else:
            client = _FakeClient(
                spaces=_SPACES_AB,
                nodes_by_space={
                    "sp-a": [_node("a1", title="甲文档")],
                    "sp-b": [_node("b1", title="乙文档")],
                },
                walk_raise_spaces={"sp-a"},
                blocks_by_obj={"obj-b1": _docx_blocks("obj-b1")},
            )
        jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
        worker = _make_worker(jobs, docs, client, pipeline=pipeline)

        outcome = await worker.process_job("job-1")
        row = jobs.rows["job-1"]
        assert outcome == "completed"  # 空间级失败不置 failed（终态语义 D7）
        (entry,) = row["failures"]
        assert entry["category"] == CATEGORY_SPACE_WALK_FAILED
        assert entry["title"] == "知识空间 空间A"
        assert "code=" in entry["message"] and "131006" in entry["message"]
        assert entry["document_id"] is None
        assert row["progress"]["imported_docs"] == 1  # 仅 B 照常
        assert row["progress"]["failed_docs"] == 0
        assert row["cursor"]["done_spaces"] == ["sp-b"]  # A 未 done（下次同步重试）
        space_entries = {e["space_id"]: e for e in row["stats"]["spaces"]}
        assert space_entries["sp-a"]["total"] == 0  # A 零导入零删除（可观测零值）
        assert space_entries["sp-b"]["imported"] == 1
        assert "deleted_docs" not in (row["stats"] or {})
        assert len(docs.created_rows) == 1  # 仅 B 建行

    await _run(root_error_arm=True)
    await _run(root_error_arm=False)


async def test_process_job_subtree_title_never_leaks_space_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """子树失败条目 title 兜底（评审 P3）：space.name 为空时用「未知」兜底——
    内部标识 space_id 不写进 failures[]（经 §4.9 REST 外泄面纪律，与
    _space_walk_failed_entry 兜底形态一致）。"""
    client = _FakeClient(
        spaces=[("sp-x", "")],  # name 为空
        walk_errors=["depth2 parent=tokX → 飞书 API 失败：code=99991679 msg=forbidden"],
        nodes=[_node("t1")],
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    failures = jobs.rows["job-1"]["failures"]
    assert failures and all(e["category"] == CATEGORY_PERMISSION_DENIED for e in failures)
    for entry in failures:
        assert entry["title"] == "知识空间 未知 子树"
    assert "sp-x" not in str(failures)  # 内部标识零外泄（含 title/message 全键）


async def test_process_job_resume_purges_stale_space_walk_failed_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """断点续跑窗内空间级失败条目防重复/陈旧（评审 P3）：阶段一对本轮将重 walk
    （非 done）的空间先剔除既有 space_walk_failed 条目再重试登记——重试成功→
    陈旧条目不残留；仍失败→本轮重新登记恰一条（failure_summary 计数不虚高）；
    done 空间条目不受影响。"""
    stale = {
        "title": "知识空间 空间A",
        "category": CATEGORY_SPACE_WALK_FAILED,
        "message": "空间遍历失败，已跳过（code=131006）",
        "document_id": None,
    }
    stale_done = {
        "title": "知识空间 已完成空间",
        "category": CATEGORY_SPACE_WALK_FAILED,
        "message": "空间遍历失败，已跳过（code=131006）",
        "document_id": None,
    }
    common_job = {
        "status": "running",
        "progress": {"total_docs": 0, "processed_docs": 0, "imported_docs": 0,
                     "failed_docs": 0, "skipped_docs": 0},
    }

    async def _run(*, raise_a: bool) -> tuple[str, dict[str, Any]]:
        client = _FakeClient(
            spaces=_SPACES_AB + [("sp-done", "已完成空间")],
            nodes_by_space={
                "sp-a": [_node("a1", title="甲文档")],
                "sp-b": [_node("b1", title="乙文档")],
            },
            walk_raise_spaces={"sp-a"} if raise_a else set(),
            blocks_by_obj={"obj-a1": _docx_blocks("obj-a1"), "obj-b1": _docx_blocks("obj-b1")},
        )
        job = dict(_pending_job())
        job.update(**common_job)
        job["failures"] = [dict(stale), dict(stale_done)]
        job["cursor"] = {"spaces": {}, "done_spaces": ["sp-done"]}
        jobs, docs, pipeline = _FakeJobsRepo({"job-1": job}), _FakeDocsRepo(), _FakePipeline()
        worker = _make_worker(jobs, docs, client, pipeline=pipeline)
        outcome = await worker.process_job("job-1")
        return outcome, jobs.rows["job-1"]

    # 正臂：A 重试成功 → 陈旧条目剔除零残留；done 空间条目保留
    outcome, row = await _run(raise_a=False)
    assert outcome == "completed"
    walk_failed = [e for e in row["failures"] if e["category"] == CATEGORY_SPACE_WALK_FAILED]
    assert walk_failed == [stale_done]  # 仅 done 空间既有条目保留（A 陈旧条目已剔）
    assert row["progress"]["imported_docs"] == 2  # A 本轮成功导入

    # 反例臂：A 重试仍失败 → 恰一条新登记（不叠加旧条目）
    outcome, row = await _run(raise_a=True)
    assert outcome == "completed"
    walk_failed = [e for e in row["failures"] if e["category"] == CATEGORY_SPACE_WALK_FAILED]
    assert len(walk_failed) == 2  # done 空间条目 + A 本轮恰好一条（不重复）
    assert walk_failed.count(stale_done) == 1
    a_entries = [e for e in walk_failed if e["title"] == "知识空间 空间A"]
    assert len(a_entries) == 1


async def test_process_job_remote_disappeared_space_silent_in_stats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MW-4 远端消失空间（D8）：本地有行、list_spaces 无 → 保守静默（零删除、
    不进 failures——space_id 属内部标识）；stats.spaces 记 local_rows 可观测。"""
    gone = _gone_local("gone-tok", space_id="sp-gone")
    docs = _FakeDocsRepo([gone])
    client = _FakeClient(spaces=[("sp1", "空间")], nodes=[])
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    assert jobs.rows["job-1"]["failures"] == []  # 静默——不进 failures/响应
    assert docs.deleted == []  # 保守零删除（回收走手动 §4.5）
    entries = {e["space_id"]: e for e in jobs.rows["job-1"]["stats"]["spaces"]}
    assert entries["sp-gone"]["local_rows"] == 1
    assert entries["sp-gone"]["total"] == 0 and entries["sp-gone"]["deleted"] == 0


async def test_process_job_stats_spaces_breakdown_import_and_delete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MW-5 stats.spaces 分解（D10）：导入/删除按空间分解——A 导入 1+删除 1、
    B 删除 1（keep unchanged 与本地全同不进计划）；stats.deleted_docs 聚合计数
    不进五数。"""
    keep_b = LocalDoc(document_id=str(uuid.uuid4()), node_token="b-keep",
                      obj_edit_time=100, catalog_path="保留文档",
                      content_hash="a" * 64, space_id="sp-b", title="保留文档")
    gone_a = _gone_local("gone-a", space_id="sp-a")
    gone_b = _gone_local("gone-b", space_id="sp-b")
    docs = _FakeDocsRepo([keep_b, gone_a, gone_b])
    client = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-a": [_node("a1", title="甲文档")],  # 新增 → 导入
            "sp-b": [_node("b-keep", title="保留文档", edit=100)],  # unchanged → 删除段可信
        },
        blocks_by_obj={"obj-a1": _docx_blocks("obj-a1")},
    )
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    row = jobs.rows["job-1"]
    assert row["stats"]["deleted_docs"] == 2  # A gone + B gone
    entries = {e["space_id"]: e for e in row["stats"]["spaces"]}
    assert entries["sp-a"]["imported"] == 1 and entries["sp-a"]["deleted"] == 1
    assert entries["sp-a"]["total"] == 1
    assert entries["sp-b"]["imported"] == 0 and entries["sp-b"]["deleted"] == 1
    assert entries["sp-b"]["total"] == 0
    assert row["progress"]["imported_docs"] == 1  # 五数不含删除


async def test_process_job_deletion_gate_per_space(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MW-6 删除门 per-space（D6）：A walk 不完整（子树失败非 root_error）→ A
    零删（导入照常）；B 完整 → 正常删（keep unchanged 不进计划）；其余空间不受
    牵连。"""
    keep_b = LocalDoc(document_id=str(uuid.uuid4()), node_token="b-keep",
                      obj_edit_time=100, catalog_path="保留文档",
                      content_hash="a" * 64, space_id="sp-b", title="保留文档")
    gone_a = _gone_local("gone-a", space_id="sp-a")
    gone_b = _gone_local("gone-b", space_id="sp-b")
    docs = _FakeDocsRepo([keep_b, gone_a, gone_b])
    client = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-a": [_node("a1", title="甲文档")],
            "sp-b": [_node("b-keep", title="保留文档", edit=100)],
        },
        walk_errors_by_space={
            "sp-a": ["depth2 parent=tokX → 飞书 API 失败：code=99991679 msg=forbidden"],
        },
        blocks_by_obj={"obj-a1": _docx_blocks("obj-a1")},
    )
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    row = jobs.rows["job-1"]
    assert row["stats"]["deleted_docs"] == 1  # 仅 B 差集可信可删
    assert docs.deleted == [gone_b.document_id]  # A 不完整零删（缺席≠已删除）
    entries = {e["space_id"]: e for e in row["stats"]["spaces"]}
    assert entries["sp-a"]["deleted"] == 0
    assert entries["sp-b"]["deleted"] == 1
    assert entries["sp-a"]["imported"] == 1  # A 导入段不受删除门牵连


async def test_process_job_deferred_step4_per_space_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MW-7 deferred 精判 per-space 隔离（D9 结构消除）：④ 收集器为每空间局部
    （实例字段已删）；连续两空间各自按本空间 local hash 精判——A 命中相同跳过、
    B 不同导入，收集器不串空间。"""
    docs = _FakeDocsRepo([
        LocalDoc(document_id=str(uuid.uuid4()), node_token="tok-a", obj_edit_time=100,
                 catalog_path="甲文档", content_hash="h-a", space_id="sp-a"),
        LocalDoc(document_id=str(uuid.uuid4()), node_token="tok-b", obj_edit_time=100,
                 catalog_path="乙文档", content_hash="h-b-old", space_id="sp-b"),
    ])
    client = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-a": [_node("tok-a", title="甲文档", edit=None)],  # ④ 候选
            "sp-b": [_node("tok-b", title="乙文档", edit=None)],  # ④ 候选
        },
    )
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)
    pulls: list[tuple[str, str]] = []

    async def _spy(unit: RemoteUnit, *, tokens: Any, obj_map: Any, space_id: str) -> str:
        pulls.append((unit.node_token, space_id))
        return {"tok-a": "h-a", "tok-b": "h-b-new"}[unit.node_token]

    monkeypatch.setattr(worker, "_pull_content_hash", _spy)

    assert not hasattr(worker, "_deferred_step4")  # 结构消除（实例字段已不存在）

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    assert pulls == [("tok-a", "sp-a"), ("tok-b", "sp-b")]  # 各自按本空间上下文精判
    row = jobs.rows["job-1"]
    assert row["progress"] == {
        "total_docs": 1,  # A ④ 相同 → 未变更不计；B ④ 不同 → 计
        "processed_docs": 1,
        "imported_docs": 1,
        "failed_docs": 0,
        "skipped_docs": 0,
    }
    entries = {e["space_id"]: e for e in row["stats"]["spaces"]}
    assert entries["sp-a"]["total"] == 0
    assert entries["sp-b"]["total"] == 1


async def test_process_job_legacy_cursor_migrated_and_progress_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MW-8 legacy cursor 迁移（D5 零 DDL）：旧平铺形状 {space_id, processed_index}
    读取时显式映射为 {spaces, done_spaces}——不抛、保住该空间进度（首单元零重复
    拉取）。"""
    client = _FakeClient(
        [_node("t1", title="文档一"), _node("t2", title="文档二")],
        blocks_by_obj={"obj-t2": _docx_blocks("obj-t2")},
    )
    job = _pending_job()
    job.update(
        status="running",
        cursor={"space_id": "sp1", "processed_index": 1},  # legacy 平铺形状
        progress={
            "total_docs": 2,
            "processed_docs": 1,
            "imported_docs": 1,
            "failed_docs": 0,
            "skipped_docs": 0,
        },
        failures=[],
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": job}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"  # legacy 形状不抛
    assert client.block_calls == ["obj-t2"]  # 进度保住：首单元零重复拉取
    cursor = jobs.rows["job-1"]["cursor"]
    assert cursor["spaces"] == {"sp1": 2}
    assert cursor["done_spaces"] == ["sp1"]
    assert jobs.rows["job-1"]["progress"]["imported_docs"] == 2


async def test_process_job_trigger_scope_scheduled_vs_manual(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MW-9 trigger 作用域（D3 执行侧门）：scheduled 行=可读空间 ∩ 用户本地行空间
    （零本地行空间跳过——零导入零 walk）；manual 行=全部可读空间。"""
    keep = LocalDoc(document_id=str(uuid.uuid4()), node_token="a-keep", obj_edit_time=100,
                    catalog_path="保留文档", content_hash="a" * 64, space_id="sp-a")
    remote_b = _node("b-new", title="乙新文档")

    async def _run(trigger: str) -> tuple[str, dict[str, Any], list[str]]:
        client = _FakeClient(
            spaces=_SPACES_AB,
            nodes_by_space={
                "sp-a": [_node("a-keep", title="保留文档", edit=100)],
                "sp-b": [remote_b],
            },
            blocks_by_obj={"obj-b-new": _docx_blocks("obj-b-new")},
        )
        docs = _FakeDocsRepo([keep])
        job = _pending_job()
        job["trigger"] = trigger
        jobs = _FakeJobsRepo({"job-1": job})
        worker = _make_worker(jobs, docs, client, pipeline=_FakePipeline())
        outcome = await worker.process_job("job-1")
        return outcome, jobs.rows["job-1"], docs.created_rows

    # scheduled：sp-b 零本地行 → 跳过（零 walk 零导入——首导绝不因 scheduled 顺带）
    outcome, row, created = await _run("scheduled")
    assert outcome == "completed"
    assert client_walk_scope(row) == ["sp-a"]  # sp-b 未 walk（作用域门在 walk 前）
    assert created == []  # sp-b 新文档零导入
    assert row["progress"]["total_docs"] == 0

    # manual：全空间遍历——sp-b 新文档照常导入
    outcome, row, created = await _run("manual")
    assert outcome == "completed"
    assert sorted(client_walk_scope(row)) == ["sp-a", "sp-b"]
    assert len(created) == 1
    assert row["progress"]["imported_docs"] == 1


def client_walk_scope(row: dict[str, Any]) -> list[str]:
    """从行 stats.spaces 反推 walk 过的空间（测试辅助——作用域观测面）。"""
    return [e["space_id"] for e in (row.get("stats") or {}).get("spaces", [])
            if "local_rows" not in e]


def _flip_active_jobs_repo() -> Any:
    """has_active 时序假体：首查放行（False）、复查拦下（True）——模拟多空间
    walk 窗口内出现进行中任务（MS-5 G7 复查原料）。"""

    class _FlipActiveJobs(_FakeJobsRepo):
        def __init__(self) -> None:
            super().__init__()
            self.has_active_calls = 0

        async def has_active(self) -> bool:
            self.has_active_calls += 1
            return self.has_active_calls >= 2  # 第 2 次（建行前复查）拦下

    return _FlipActiveJobs()


def test_scheduled_sync_any_space_meaningful_creates_one_row() -> None:
    """MS-1 任一空间 meaningful 建 1 行（D1 单任务多空间）：A unchanged、B 变更 →
    恰建 1 行（trigger=scheduled）+ 入队；每空间 walk 一次共享。"""
    docs = _FakeDocsRepo([
        LocalDoc(document_id=str(uuid.uuid4()), node_token="a-keep", obj_edit_time=100,
                 catalog_path="保留文档", content_hash="a" * 64, space_id="sp-a"),
        LocalDoc(document_id=str(uuid.uuid4()), node_token="b-doc", obj_edit_time=100,
                 catalog_path="乙文档", content_hash=None, space_id="sp-b"),
    ])
    jobs = _FakeJobsRepo()
    client = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-a": [_node("a-keep", title="保留文档", edit=100)],  # unchanged
            "sp-b": [_node("b-doc", title="乙文档", edit=200)],  # 变更
        },
    )
    enqueue: list[str] = []
    created = _run_sync(jobs, docs, client, enqueue=enqueue)
    assert created == 1
    assert jobs.created[0]["trigger"] == "scheduled"
    assert enqueue == [jobs.created[0]["job_id"]]
    assert sorted(client.walk_calls) == ["sp-a", "sp-b"]  # 每空间恰 walk 一次


def test_scheduled_sync_gates_are_per_space() -> None:
    """MS-2 门 per-space（D11）：A walk 不完整 → A 零贡献（不再整轮放弃）；
    B 完整且有变更 → 照常建 1 行。反例：仅 A 有变更且 A 被门挡 → 零建行。"""
    changed = LocalDoc(document_id=str(uuid.uuid4()), node_token="a-doc", obj_edit_time=100,
                       catalog_path="甲文档", content_hash=None, space_id="sp-a")
    b_doc = LocalDoc(document_id=str(uuid.uuid4()), node_token="b-doc", obj_edit_time=100,
                     catalog_path="乙文档", content_hash=None, space_id="sp-b")

    # 正臂：A 门挡、B 变更 → 建 1 行
    docs = _FakeDocsRepo([changed, b_doc])
    jobs = _FakeJobsRepo()
    client = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-a": [_node("a-doc", title="甲文档", edit=200)],
            "sp-b": [_node("b-doc", title="乙文档", edit=200)],
        },
        walk_errors_by_space={
            "sp-a": ["depth2 parent=tokX → 飞书 API 失败：code=99991679 msg=forbidden"],
        },
    )
    assert _run_sync(jobs, docs, client) == 1

    # 反例：仅 A 有变更且 A 被门挡、B unchanged → 零建行
    docs2 = _FakeDocsRepo([changed])
    jobs2 = _FakeJobsRepo()
    client2 = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-a": [_node("a-doc", title="甲文档", edit=200)],
            "sp-b": [_node("b-keep", title="保留文档", edit=100)],
        },
        walk_errors_by_space={
            "sp-a": ["depth2 parent=tokX → 飞书 API 失败：code=99991679 msg=forbidden"],
        },
    )
    assert _run_sync(jobs2, docs2, client2) == 0
    assert jobs2.created == []


def test_scheduled_sync_first_import_never_via_scheduled() -> None:
    """MS-3 首导不走 scheduled（D3 判定侧锁）：用户零本地行空间跳过（零 walk）+
    info 门日志——新空间首导走手动。执行侧双锁的另一半在 MW-9（scheduled 行作用域）。"""
    docs = _FakeDocsRepo([
        LocalDoc(document_id=str(uuid.uuid4()), node_token="a-keep", obj_edit_time=100,
                 catalog_path="保留文档", content_hash="a" * 64, space_id="sp-a"),
    ])
    jobs = _FakeJobsRepo()
    client = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-a": [_node("a-keep", title="保留文档", edit=100)],  # unchanged
            "sp-b": [_node("b-new", title="乙新文档", edit=1)],  # 新空间待首导
        },
    )
    assert _run_sync(jobs, docs, client) == 0  # 零建行（sp-b 被首导门挡、sp-a unchanged）
    assert jobs.created == []
    assert client.walk_calls == ["sp-a"]  # sp-b 判定侧未 walk（门在 walk 前）


def test_scheduled_sync_no_row_when_all_spaces_zero_change() -> None:
    """MS-4 全零变更不建行：双空间 diff 均 unchanged 且无删除 → 0 行（仅日志）。"""
    docs = _FakeDocsRepo([
        LocalDoc(document_id=str(uuid.uuid4()), node_token="a1", obj_edit_time=100,
                 catalog_path="甲一", content_hash=None, space_id="sp-a"),
        LocalDoc(document_id=str(uuid.uuid4()), node_token="b1", obj_edit_time=100,
                 catalog_path="乙一", content_hash=None, space_id="sp-b"),
    ])
    jobs = _FakeJobsRepo()
    client = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-a": [_node("a1", title="甲一", edit=100)],
            "sp-b": [_node("b1", title="乙一", edit=100)],
        },
    )
    assert _run_sync(jobs, docs, client) == 0
    assert jobs.created == []


def test_scheduled_sync_has_active_recheck_before_create() -> None:
    """MS-5 建行前 has_active 复查（G7）：多空间 walk 窗口内出现进行中任务 →
    复查拦下零建行（initial 门放行、复查拦下——时序假体）。"""
    docs = _FakeDocsRepo([
        LocalDoc(document_id=str(uuid.uuid4()), node_token="b-doc", obj_edit_time=100,
                 catalog_path="乙文档", content_hash=None, space_id="sp-b"),
    ])
    jobs = _flip_active_jobs_repo()
    client = _FakeClient(
        spaces=_SPACES_AB,
        nodes_by_space={
            "sp-b": [_node("b-doc", title="乙文档", edit=200)],  # meaningful
        },
    )
    enqueue: list[str] = []
    seen = enqueue

    def _provider() -> Any:
        return client

    def _enqueue(job_id: str) -> None:
        seen.append(job_id)

    created = asyncio.run(
        scheduled_sync_once(
            jobs=jobs,  # type: ignore[arg-type]
            docs=docs,  # type: ignore[arg-type]
            client_provider=_provider,
            enqueue=_enqueue,
        )
    )
    assert created == 0
    assert jobs.created == []
    assert jobs.has_active_calls == 2  # initial 门 + 建行前复查各一次


# ---------------------------------------------------------------------------
# 仓储/装配协作面
# ---------------------------------------------------------------------------


def test_resolve_spaces_empty_list_rejected() -> None:
    """RT-1 空列表拒：零可读空间仍拒 FeishuClientError「无可用知识空间」（D4）。"""

    class _Empty:
        async def list_spaces(self) -> list[Any]:
            return []

    with pytest.raises(FeishuClientError, match="无可用知识空间"):
        asyncio.run(resolve_spaces(_Empty()))


def test_resolve_spaces_returns_all_multi_space() -> None:
    """RT-2 多空间全返回：list_spaces() 全量返回不截断不挑首（D4 全空间遍历裁决）。"""

    class _Multi:
        async def list_spaces(self) -> list[Any]:
            return [
                type("S", (), {"space_id": "sp-8", "name": "八"})(),
                type("S", (), {"space_id": "sp-9", "name": "九"})(),
            ]

    spaces = asyncio.run(resolve_spaces(_Multi()))
    assert [s.space_id for s in spaces] == ["sp-8", "sp-9"]


def test_resolve_spaces_single_space() -> None:
    """RT-3 单空间：单空间直返（唯一元素，形态与多空间一致）。"""

    class _Single:
        async def list_spaces(self) -> list[Any]:
            return [type("S", (), {"space_id": "sp-only", "name": "唯一"})()]

    spaces = asyncio.run(resolve_spaces(_Single()))
    assert [s.space_id for s in spaces] == ["sp-only"]


async def test_process_job_bound_space_id_still_full_traversal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RT-4 FEISHU_SPACE_ID 弃用回归锁（D4）：settings 绑定已设仍全空间遍历——
    绑定值零消费（多空间全部 walk + 导入），任务 completed。本机 .env 若已配置
    真实绑定值同样被钉住忽略（单元面环境无关）。"""
    from app.core.config import feishu_settings

    monkeypatch.setattr(feishu_settings, "space_id", "sp-bound", raising=False)
    client = _FakeClient(
        spaces=[("sp-bound", "绑定空间"), ("sp-other", "其他空间")],
        nodes_by_space={
            "sp-bound": [_node("b1", title="绑定文档")],
            "sp-other": [_node("o1", title="其他文档")],
        },
        blocks_by_obj={"obj-b1": _docx_blocks("obj-b1"), "obj-o1": _docx_blocks("obj-o1")},
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    assert sorted(client.walk_calls) == ["sp-bound", "sp-other"]  # 绑定不缩作用域
    progress = jobs.rows["job-1"]["progress"]
    assert progress == {
        "total_docs": 2,
        "processed_docs": 2,
        "imported_docs": 2,
        "failed_docs": 0,
        "skipped_docs": 0,
    }


def test_repo_classes_exposed_for_production_wiring() -> None:
    """生产装配依赖面存在（真仓储由 integration 覆盖）。"""
    assert KbImportJobRepository is not None
    assert FeishuImportDocRepository is not None


async def test_process_job_cascade_delete_logged_per_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2 审计留痕：差集级联删除逐文档 BusinessLog（document_id+node_token+title+
    job_id，action=kb_import_cascade_delete）——删除动作可回查（§4.5 手动删除尚有
    kb_purge 日志，后台删除不缺审计粒度）。"""
    from app.rag import import_worker as iw

    logged: list[tuple[str, str]] = []

    class _SpyLog:
        def __init__(self, *, message: str, action: str = "", **kw: Any) -> None:
            logged.append((action, message))

        def info(self, *a: Any, **k: Any) -> None:
            pass

        def warning(self, *a: Any, **k: Any) -> None:
            pass

        def error(self, *a: Any, **k: Any) -> None:
            pass

    monkeypatch.setattr(iw, "BusinessLog", _SpyLog)

    keep_row = LocalDoc(
        document_id="44444444-4444-4444-8444-444444444444",
        node_token="keep",
        obj_edit_time=100,
        catalog_path="保留文档",
        content_hash="a" * 64,
        space_id="sp1",
        title="保留文档",
    )
    gone_row = LocalDoc(
        document_id="33333333-3333-4333-8333-333333333333",
        node_token="gone",
        obj_edit_time=1,
        catalog_path="旧文档",
        content_hash=None,
        space_id="sp1",
        title="旧文档",
    )
    docs = _FakeDocsRepo([keep_row, gone_row])
    client = _FakeClient([_node("keep", title="保留文档", edit=100)])
    jobs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    await worker.process_job("job-1")

    cascade_logs = [(a, m) for a, m in logged if a == "kb_import_cascade_delete"]
    assert len(cascade_logs) == 1  # 逐文档一条（非聚合计数）
    (_, message) = cascade_logs[0]
    assert "33333333-3333-4333-8333-333333333333" in message  # document_id
    assert "gone" in message  # node_token
    assert "旧文档" in message  # title
    assert "job-1" in message  # 任务关联


# ---------------------------------------------------------------------------
# sheet(30) 装配后回填段（§1.18 v1.20 30 行：placeholder 翻转 + rows/col_count 物化；
# 超限降级留痕 parse_meta；失败保留占位不算文档失败；重入队幂等；bitable 零回填）
# ---------------------------------------------------------------------------


def _sdk_sheet(bid: str, parent: str, token: str = "shT0kEn") -> Any:
    """sheet(30) 块假体（SDK 内省 Sheet{token, row_size, column_size}）。"""
    payload = type("Sheet", (), {"token": token, "row_size": 3, "column_size": 2})()
    return type(
        "B", (), {"block_id": bid, "parent_id": parent, "children": [], "block_type": 30, "sheet": payload}
    )()


def _sdk_bitable(bid: str, parent: str, token: str = "biT0kEn") -> Any:
    """bitable(18) 块假体（SDK 内省 Bitable{token, view_type}）。"""
    payload = type("Bitable", (), {"token": token, "view_type": 0})()
    return type(
        "B", (), {"block_id": bid, "parent_id": parent, "children": [], "block_type": 18, "bitable": payload}
    )()


def _sheet_value_data(
    rows: list[list[str]], *, tr: int = 0, tc: int = 0, tcell: int = 0
) -> Any:
    from app.rag.feishu_client import SheetValuesData

    return SheetValuesData(rows=rows, truncated_rows=tr, truncated_cols=tc, truncated_cells=tcell)


def _iter_all(node: Any) -> Any:
    from collections import deque

    queue = deque([node])
    while queue:
        cur = queue.popleft()
        yield cur
        queue.extend(cur.children)


def _blocks_with_sheet() -> list[Any]:
    """page 根 + 文本块 + sheet(30) 块（sheet 在 page children 序内）。"""
    return [_sdk_page(["b0", "sh1"]), _sdk_text("b0", "段落", "page1"), _sdk_sheet("sh1", "page1")]


async def test_sheet_backfill_materializes_rows_and_flips_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回填接线主线：docx 单元含 sheet 块 → 升格占位表被扫描、sheets 值矩阵物化
    meta.rows/col_count、placeholder 翻 false；零截断零失败 → sheet_backfill 键省略、
    degraded_blocks 零 sheet 键（升格非降级——契约 30 行）。"""
    from app.rag import import_worker as iw
    from app.rag.ir_schema import IrNodeType

    client = _FakeClient(
        [_node("t1", title="含表文档")],
        blocks_by_obj={"obj-t1": _blocks_with_sheet()},
        sheet_values={"shT0kEn": _sheet_value_data([["表头A", "表头B"], ["1", "2"]])},
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    captured: dict[str, Any] = {}

    async def _fake_put(user_id: str, doc_id: str, root: Any, *, client: Any = None) -> str:
        captured["root"] = root
        return f"kb/{user_id}/{doc_id}/ir.json"

    monkeypatch.setattr(iw, "put_ir_json", _fake_put)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    assert client.sheet_calls == ["shT0kEn"]  # 恰一次拉取（token 寻址）
    sheet_node = next(n for n in _iter_all(captured["root"]) if n.id == "fs:blk:sh1")
    assert sheet_node.type is IrNodeType.TABLE
    assert sheet_node.meta["placeholder"] is False  # 回填完成翻转
    assert sheet_node.meta["rows"] == [["表头A", "表头B"], ["1", "2"]]  # 物化矩阵（含表头首行）
    assert sheet_node.meta["col_count"] == 2
    assert sheet_node.text == "[sheet]"  # 占位字面恒保留（纯文本消费面兜底）
    row = docs.created_rows[0]
    assert "sheet_backfill" not in row["parse_meta"]["feishu"]  # 零截断零失败 → 键省略
    assert "degraded_blocks" not in row["parse_meta"]["feishu"]  # 升格不计入（契约 30 行）


async def test_sheet_backfill_truncation_traces_to_parse_meta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """超限降级留痕（真实落到 parse_meta，非注释声明）：护栏截断计数入
    parse_meta.feishu.sheet_backfill（0 值省略键）+ degraded_blocks 落
    sheet_backfill_truncated 计数。"""
    from app.rag import import_worker as iw

    client = _FakeClient(
        [_node("t1", title="超限表文档")],
        blocks_by_obj={"obj-t1": _blocks_with_sheet()},
        sheet_values={"shT0kEn": _sheet_value_data([["a", "b"]], tr=2, tc=1, tcell=3)},
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    async def _fake_put(user_id: str, doc_id: str, root: Any, *, client: Any = None) -> str:
        return f"kb/{user_id}/{doc_id}/ir.json"

    monkeypatch.setattr(iw, "put_ir_json", _fake_put)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"  # 截断≠文档失败（内容保留前 N）
    feishu = docs.created_rows[0]["parse_meta"]["feishu"]
    assert feishu["sheet_backfill"] == {
        "truncated_rows": 2,
        "truncated_cols": 1,
        "truncated_cells": 3,
    }
    assert feishu["degraded_blocks"] == {"sheet_backfill_truncated": 1}  # 超限降级留痕


async def test_sheet_backfill_failure_keeps_placeholder_and_job_completes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回填失败：占位保留（placeholder 维持 true、零 rows）+ parse_meta 留痕
    （failed + failed_categories 失败分类）+ 不算文档失败（任务照常 completed、
    imported=1——27 行 image 先例同款）。"""
    from app.rag import import_worker as iw
    from app.rag.feishu_client import FeishuSheetValuesError

    client = _FakeClient(
        [_node("t1", title="失败表文档")],
        blocks_by_obj={"obj-t1": _blocks_with_sheet()},
        sheet_errors={"shT0kEn": FeishuSheetValuesError(
            "飞书 API 失败：code=99991672 msg=denied", category="permission"
        )},
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    captured: dict[str, Any] = {}

    async def _fake_put(user_id: str, doc_id: str, root: Any, *, client: Any = None) -> str:
        captured["root"] = root
        return f"kb/{user_id}/{doc_id}/ir.json"

    monkeypatch.setattr(iw, "put_ir_json", _fake_put)

    outcome = await worker.process_job("job-1")

    assert outcome == "completed"
    row = jobs.rows["job-1"]
    assert row["progress"]["imported_docs"] == 1  # 不算文档失败
    assert row["failures"] == []  # 不进失败清单（回填失败≠单元失败）
    sheet_node = next(n for n in _iter_all(captured["root"]) if n.id == "fs:blk:sh1")
    assert sheet_node.meta["placeholder"] is True  # 占位保留
    assert "rows" not in sheet_node.meta
    feishu = docs.created_rows[0]["parse_meta"]["feishu"]
    assert feishu["sheet_backfill"] == {"failed": 1, "failed_categories": {"permission": 1}}
    assert "degraded_blocks" not in feishu  # 失败不落 degraded_blocks（保留占位非降级留痕）


async def test_bitable_placeholder_not_backfilled_this_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """bitable(18)：升格占位形态保留、token 留痕即终点——本批零回填（sheets 通道
    不寻址 Base API 域，回填协议挂后续工单不钉）。"""
    from app.rag import import_worker as iw

    blocks = [
        _sdk_page(["b0", "bi1"]),
        _sdk_text("b0", "段落", "page1"),
        _sdk_bitable("bi1", "page1"),
    ]
    client = _FakeClient(
        [_node("t1", title="含多维表文档")],
        blocks_by_obj={"obj-t1": blocks},
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    captured: dict[str, Any] = {}

    async def _fake_put(user_id: str, doc_id: str, root: Any, *, client: Any = None) -> str:
        captured["root"] = root
        return f"kb/{user_id}/{doc_id}/ir.json"

    monkeypatch.setattr(iw, "put_ir_json", _fake_put)

    await worker.process_job("job-1")

    assert client.sheet_calls == []  # 零 sheets API 调用
    bitable_node = next(n for n in _iter_all(captured["root"]) if n.id == "fs:blk:bi1")
    assert bitable_node.meta["placeholder"] is True  # 占位形态保留
    assert bitable_node.meta["bitable_token"] == "biT0kEn"  # 原值留痕
    assert "rows" not in bitable_node.meta
    assert "sheet_backfill" not in docs.created_rows[0]["parse_meta"]["feishu"]


async def test_backfill_sheet_placeholders_rerun_idempotent() -> None:
    """重入队幂等（函数级）：同一树重跑回填段——已回填（placeholder=false）节点
    跳过（零重复拉取、零重复写、零重复计数）；bitable/image 占位非 sheets 通道
    恒跳过。"""
    from app.rag.ir_schema import IrNode
    from app.rag.import_worker import backfill_sheet_placeholders

    doc = IrNode(
        id="fs:node:t1",
        type="document",
        meta={"raw_type": "docx"},
        children=[
            IrNode(
                id="fs:blk:sh1",
                parent_id="fs:node:t1",
                type="table",
                meta={"raw_type": "feishu.sheet", "placeholder": True, "sheet_token": "tok1"},
            ),
            IrNode(
                id="fs:blk:bi1",
                parent_id="fs:node:t1",
                type="table",
                meta={"raw_type": "feishu.bitable", "placeholder": True, "bitable_token": "tok2"},
            ),
            IrNode(
                id="fs:blk:img1",
                parent_id="fs:node:t1",
                type="image",
                meta={"raw_type": "feishu.image", "placeholder": True, "image_token": "tok3"},
            ),
        ],
    )
    calls: list[str] = []

    async def _fetch(token: str) -> Any:
        calls.append(token)
        return _sheet_value_data([["a", "b"]], tr=1, tc=0, tcell=2)

    report1 = await backfill_sheet_placeholders(doc, _fetch)

    assert calls == ["tok1"]  # bitable/image 不经 sheets 通道
    assert report1.backfilled == 1
    assert report1.truncated_nodes == 1 and report1.truncated_rows == 1 and report1.truncated_cells == 2

    rows_before = next(n for n in doc.children if n.id == "fs:blk:sh1").meta["rows"]
    report2 = await backfill_sheet_placeholders(doc, _fetch)

    assert calls == ["tok1"]  # 重跑零重复拉取
    assert report2.backfilled == 0  # 零重复写
    assert report2.truncated_nodes == 0 and report2.truncated_rows == 0  # 零重复计数
    node = next(n for n in doc.children if n.id == "fs:blk:sh1")
    assert node.meta["placeholder"] is False and node.meta["rows"] is rows_before  # 树未被二次改写


async def test_process_job_requeue_completed_no_double_backfill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worker 缝重入队幂等：终态任务重跑直返（不重复导入）→ sheets 拉取调用数
    不变（不重复写、不重复计数）。"""
    from app.rag import import_worker as iw

    client = _FakeClient(
        [_node("t1", title="含表文档")],
        blocks_by_obj={"obj-t1": _blocks_with_sheet()},
        sheet_values={"shT0kEn": _sheet_value_data([["a", "b"]])},
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)

    async def _fake_put(user_id: str, doc_id: str, root: Any, *, client: Any = None) -> str:
        return f"kb/{user_id}/{doc_id}/ir.json"

    monkeypatch.setattr(iw, "put_ir_json", _fake_put)

    await worker.process_job("job-1")
    assert client.sheet_calls == ["shT0kEn"]

    outcome2 = await worker.process_job("job-1")  # 同一任务重跑（重入队）

    assert outcome2 == "completed"  # 终态幂等直返
    assert client.sheet_calls == ["shT0kEn"]  # 零重复拉取
    assert len(docs.created_rows) == 1  # 零重复建行


# ---------------------------------------------------------------------------
# 判定序④同源比对（评审 P1：_pull_content_hash 与本地 ingest 链同组合——
# tokens/obj_map 全量供给 + sheet(30) 回填后取 hash；缺任一段则含 sheet 块或
# mention_doc 引用的文档两侧 hash 恒异 → obj_edit_time 缺失文档每轮恒判「变更」
# → 级联删+全量重导死循环）
# ---------------------------------------------------------------------------


async def test_pull_content_hash_same_source_parity_with_ingest_combo() -> None:
    """④ 兜底 hash 与本地口径同源：参照 hash 由 ingest 组合第一性构建（不经共享
    helper——避免循环自证）：map_blocks(tokens/obj_map) → build → catalog → attach →
    回填 → chunk。断言 pull 侧 hash 与之一致且回填真被触达。"""
    from app.rag.chunker import ChunkingConfig, chunk_forest
    from app.rag.feishu_client import SheetValuesData
    from app.rag.feishu_mapper import build_document_node, map_blocks
    from app.rag.import_worker import backfill_sheet_placeholders
    from app.rag.tree_assembler import attach_block_tree

    blocks = _blocks_with_sheet()
    client = _FakeClient(
        [],
        blocks_by_obj={"obj-d1": blocks},
        sheet_values={"shT0kEn": _sheet_value_data([["列甲", "列乙"], ["甲1", "乙1"]])},
    )
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)
    unit = _remote(token="d1", edit=None)
    tokens = frozenset({"d1"})
    obj_map = {"d1": "obj-d1"}

    # 参照（本地 ingest 同组合第一性构建，不经 helper）
    mapping = map_blocks(
        blocks, space_id="sp1", node_token="d1",
        known_node_tokens=tokens, node_token_by_obj_token=obj_map,
    )
    doc_node = build_document_node(
        node_token="d1", title="文档一", obj_type="docx",
        obj_edit_time=None, space_id="sp1",
    )
    doc_node.catalog_ids = ["fs:node:d1"]
    doc_node.catalog_path = ["文档一"]
    attach_block_tree(doc_node, mapping.refs, root_order=mapping.root_order)

    async def _fetch(token: str) -> SheetValuesData:
        return SheetValuesData(rows=[["列甲", "列乙"], ["甲1", "乙1"]])

    await backfill_sheet_placeholders(doc_node, _fetch)
    local_hash = chunk_forest(doc_node, config=ChunkingConfig())[0].document_content_hash

    pulled = await worker._pull_content_hash(
        unit, tokens=tokens, obj_map=obj_map, space_id="sp1"
    )

    assert client.sheet_calls == ["shT0kEn"]  # pull 侧回填真被触达
    assert pulled == local_hash
    assert pulled and pulled != "<pull-failed>"


async def test_pull_content_hash_file_uses_file_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """④ 兜底 file 分支同样走 download_file（与 _download_attachment 同通道）——
    否则 obj_edit_time 缺失的附件文档每轮恒判「变更」（下载恒 403 → 哨兵值）。"""
    import app.rag.chunker as chunker_mod
    import app.rag.normalizers as normalizers_mod

    normalized_doc = type("D", (), {})()
    monkeypatch.setattr(
        normalizers_mod,
        "normalize_document",
        lambda data, ext, **kw: type("N", (), {"document": normalized_doc})(),
    )
    monkeypatch.setattr(
        chunker_mod,
        "chunk_forest",
        lambda doc, config=None: [type("C", (), {"document_content_hash": "c" * 64})()],
    )

    client = _FakeClient([], download=b"%PDF-1.7 body")
    jobs, docs, pipeline = _FakeJobsRepo({"job-1": _pending_job()}), _FakeDocsRepo(), _FakePipeline()
    worker = _make_worker(jobs, docs, client, pipeline=pipeline)
    unit = _remote(token="f1", obj_type="file", edit=None, title="手册.pdf")

    pulled = await worker._pull_content_hash(
        unit, tokens=frozenset(), obj_map={}, space_id="sp1"
    )

    assert pulled == "c" * 64
    assert client.file_calls == ["obj-f1"]
    assert client.media_calls == []


# ---------------------------------------------------------------------------
# 回填意外异常归一（评审 P3：backfill 只捕 FeishuClientError → 意外异常经单元兜底
# 整文档失败（normalize_failed）且栈含正文片段落 error 日志——契约「回填失败保留
# 占位、不算文档失败」须无条件成立；留痕只记类型名，零 payload）
# ---------------------------------------------------------------------------


async def test_backfill_unexpected_error_counts_category_and_keeps_placeholder() -> None:
    from app.rag.ir_schema import IrNode
    from app.rag.import_worker import backfill_sheet_placeholders

    doc = IrNode(
        id="fs:node:t1",
        type="document",
        meta={"raw_type": "docx"},
        children=[
            IrNode(
                id="fs:blk:shX",
                parent_id="fs:node:t1",
                type="table",
                meta={"raw_type": "feishu.sheet", "placeholder": True, "sheet_token": "tokX"},
            ),
        ],
    )

    async def _fetch(token: str) -> Any:
        raise RuntimeError("boom 含正文片段内容")  # 非 FeishuClientError 意外异常

    report = await backfill_sheet_placeholders(doc, _fetch)

    node = doc.children[0]
    assert node.meta["placeholder"] is True  # 占位保留
    assert "rows" not in node.meta
    assert report.failed == 1
    assert report.failed_categories == {"unexpected:RuntimeError": 1}  # 类型名，零消息内容
    assert report.parse_meta_block() == {
        "failed": 1,
        "failed_categories": {"unexpected:RuntimeError": 1},
    }
