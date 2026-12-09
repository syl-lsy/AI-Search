"""飞书 image(27) 图片占位回填编排（REQ-072/A58，KB 图片管线批 2）。

与 `backfill_sheet_placeholders` 同构（§1.18 v1.20 30 行先例）：装配后、切分前同步
执行；**幂等**（非占位节点跳过）；**失败保留占位不算文档失败**；计数进
`parse_meta.feishu.image_backfill`（§1.7 v1.34 ②）；超 `kb.image.max_images_per_doc`
截断计 `truncated`。

单文档一沙箱：全部图片票据随任务清单一次写入沙箱，脚本逐张 lease→直连飞书下载→
净化→PUT 中继；本模块只做编排与落库/IR 回填，**不碰图片字节**。

失败语义（方案 §3.E 矩阵，统一原则：图片是文档的附属物——任何图片级失败都不上调为
文档级失败）：沙箱关闭 → `sandbox: "disabled"` + `failed.sandbox_disabled`；创建/
执行不可用 → `failed.sandbox_unavailable`；下载失败 → `download_failed`；字节非法 →
`image_invalid`；上传失败 → `store_failed`（封闭枚举，零飞书错误原文）。

G3：`kb.image.enabled=false`（缺省）时本模块**不被调用**（worker 闸门），IR / ir.json
/ parse_meta / kb_chunks 逐字节现状。
"""

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.core.logger import BusinessLog
from app.db.models.kb_image import KbImage, image_backfill_meta
from app.db.session import get_session_factory
from app.rag.ir_schema import IrNode, IrNodeType
from app.rag.image_sandbox import (
    IMAGE_LONG_EDGE_MAX,
    ImageJobItem,
    ImageJobOutcome,
    ImageJobResult,
    SandboxJobUnavailable,
    get_image_sandbox_client,
    get_relay_origin,
)
from app.rag.kb_image_ticket import new_ticket, ticket_expiry

__all__ = [
    "ImageBackfillReport",
    "KbImageRowStore",
    "MAX_IMAGE_DIMENSION",
    "backfill_image_placeholders",
    "collect_image_placeholders",
]

#: 宽高值域（契约 §1.23：1~16384；越界置 None——仅展示、不参与任何安全判定）
MAX_IMAGE_DIMENSION: int = 16384
_IMAGE_RAW_TYPE = "feishu.image"
_BLOCK_ID_PREFIX = "fs:blk:"
#: block_id ASCII 白名单（与服务层 `_BLOCK_ID_CHARS` 一致——对象键尾段卫生；
#: 不再用 `str.isalnum()` 的 Unicode 语义，P3 统一）
_BLOCK_ID_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
)
#: 飞书素材 token 白名单（入库前校验——非法值记 image_invalid，防中继魔数字节进解码器）
_IMAGE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
#: 票据 TTL 额外裕量（P3-6 fail-closed：覆盖沙箱 ready 窗口 ≤60s，避免票据在作业
#: 实际开始前过期导致 content PUT 被误拒）
_TICKET_READY_MARGIN_S = 60
_VALID_EXT = frozenset({"png", "jpg", "jpeg", "webp", "gif", "bmp", "tiff"})
_VALID_MIME = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp", "image/tiff"}
)
_FALLBACK_IMAGE_KEYS = {
    "sandbox_unavailable": "sandbox_unavailable",
    "sandbox_disabled": "sandbox_disabled",
    "download_failed": "download_failed",
    "image_invalid": "image_invalid",
    "store_failed": "store_failed",
}


@dataclass
class ImageBackfillReport:
    """回填段产物（parse_meta.feishu.image_backfill 原料——§1.7 v1.34 ②）。"""

    enabled: bool = True
    total: int = 0
    stored: int = 0
    failed: dict[str, int] = field(default_factory=dict)
    truncated: int = 0
    sandbox: str | None = None
    #: 原图缺失计数（img-OQ-09：original 不阻断 stored，仅留痕——不进 parse_meta 契约）
    original_missing: int = 0

    def parse_meta_block(self) -> dict[str, Any]:
        """parse_meta 块（0 值省略键；`enabled` 恒显式——本报告只在开关开启时产生）。"""
        return image_backfill_meta(
            total=self.total,
            stored=self.stored,
            failed=self.failed,
            truncated=self.truncated,
            sandbox=self.sandbox,
        )

    def count_failed(self, reason: str) -> None:
        key = _FALLBACK_IMAGE_KEYS.get(reason, "store_failed")
        self.failed[key] = self.failed.get(key, 0) + 1


def collect_image_placeholders(root: IrNode) -> list[IrNode]:
    """整树先序收集 image(27) 未回填占位（raw_type=feishu.image + placeholder=true）。"""
    out: list[IrNode] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if (
            node.type is IrNodeType.IMAGE
            and str(node.meta.get("raw_type") or "") == _IMAGE_RAW_TYPE
            and node.meta.get("placeholder") is True
        ):
            out.append(node)
        stack.extend(reversed(node.children))
    return out


#: 文本类块（可产出 chunk 的块）类型——先序邻接判定用（data-model §1.23 v1.36 邻块语义）
_TEXT_BLOCK_TYPES: frozenset[str] = frozenset(
    {
        IrNodeType.HEADING.value,
        IrNodeType.PARAGRAPH.value,
        IrNodeType.LIST.value,
        IrNodeType.QUOTE.value,
        IrNodeType.TABLE.value,
        IrNodeType.CODE.value,
    }
)


def preceding_text_block_map(root: IrNode) -> dict[str, str | None]:
    """图片节点 id → **先序紧邻的前一个文本类块** node_id（找不到置 None）。

    data-model §1.23 v1.36 钉正（img-OQ-11 修订）：`kb_images.parent_node_id` 不再是
    「IR 父块」（飞书 mapper 块级扁平现实下父块常是 page 文档节点，无上下文语义），
    改为该图片节点在 IR 先序遍历中**紧邻的前一个 heading/paragraph/list/quote/table/
    code 块**的 node_id（答案出图路径②「文本块命中带出其邻近图片」的查询键）。图片
    位于文档最前（无任何文本前驱）→ None。
    """
    out: dict[str, str | None] = {}
    last_text: str | None = None
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type is IrNodeType.IMAGE:
            out[node.id] = last_text
        elif node.type.value in _TEXT_BLOCK_TYPES:
            last_text = node.id
        stack.extend(reversed(node.children))
    return out


def _block_id_of(node: IrNode) -> str:
    block_id = str(node.meta.get("block_id") or "")
    if block_id:
        return block_id
    return node.id[len(_BLOCK_ID_PREFIX) :] if node.id.startswith(_BLOCK_ID_PREFIX) else node.id


def _valid_dimension(value: int | None) -> int | None:
    if value is None or value < 1 or value > MAX_IMAGE_DIMENSION:
        return None
    return value


class KbImageRowStore:
    """kb_images 行仓储（worker 短事务自管 session——图外组件例外口径，同导入仓储）。

    方法面供 `backfill_image_placeholders` 消费（单测注入假体零 DB）：
    `prepare` 建/重置 pending 行、`finalize_dimensions` 写宽高并回读行投影、
    `mark_failed` 失败终态。
    """

    def __init__(self, session_factory: Any | None = None) -> None:
        self._session_factory = session_factory or get_session_factory()

    async def prepare(
        self,
        *,
        doc_id: str,
        node_id: str,
        user_id: str,
        parent_node_id: str | None,
        block_id: str,
        image_token: str,
        ticket_hash: str,
        expires_at: datetime,
    ) -> str:
        """建行或重置为 pending（UNIQUE(doc_id,node_id) 幂等；重入队可重跑）。"""
        doc_uuid = uuid.UUID(str(doc_id))
        image_uuid = uuid.UUID(str(user_id))
        async with self._session_factory() as session:
            row = await session.scalar(
                select(KbImage)
                .where(KbImage.doc_id == doc_uuid, KbImage.node_id == node_id)
                .with_for_update()
            )
            if row is None:
                row = KbImage(
                    doc_id=doc_uuid,
                    node_id=node_id,
                    user_id=image_uuid,
                    parent_node_id=parent_node_id,
                    block_id=block_id,
                    image_token=image_token,
                    status="pending",
                )
                session.add(row)
            else:
                row.parent_node_id = parent_node_id
                row.block_id = block_id
                row.image_token = image_token
                row.status = "pending"
                row.fail_reason = None
            row.ticket_hash = ticket_hash
            row.ticket_expires_at = expires_at
            await session.commit()
            return str(row.id)

    async def finalize_dimensions(
        self, row_id: str, *, width: int | None, height: int | None
    ) -> dict[str, Any] | None:
        """写宽高并回读行投影；行非 `stored`（中继未完成）→ None（调用方记失败）。"""
        async with self._session_factory() as session:
            row = await session.get(KbImage, uuid.UUID(str(row_id)))
            if row is None or row.status != "stored":
                return None
            row.width = _valid_dimension(width)
            row.height = _valid_dimension(height)
            await session.commit()
            return {
                "object_key": row.object_key,
                "original_object_key": row.original_object_key,
                "ext": row.ext,
                "content_type": row.content_type,
                "width": row.width,
                "height": row.height,
            }

    async def mark_failed(self, row_id: str, reason: str) -> None:
        """失败终态（票据置 null——不可再用于任何用途）。

        **状态守卫（P1-2/P2-1）**：中继 PUT 在途时后台收口（清单失败/缺失）可能迟到——
        若行已被中继置 `stored`（净化件已落桶），拒绝覆盖（行锁 + CAS 语义，保护
        已成功落桶的图片不被误标失败）。
        """
        async with self._session_factory() as session:
            row = await session.scalar(
                select(KbImage)
                .where(KbImage.id == uuid.UUID(str(row_id)))
                .with_for_update()
            )
            if row is None:
                return
            if row.status == "stored":
                await session.rollback()
                return
            row.status = "failed"
            row.fail_reason = _FALLBACK_IMAGE_KEYS.get(reason, "store_failed")
            row.ticket_hash = None
            row.ticket_expires_at = None
            await session.commit()


def _image_spec(spec: Mapping[str, Any] | None) -> dict[str, Any]:
    """Agent Spec `kb.image` 子节（缺失回落代码缺省——灰度安全）。"""
    if not isinstance(spec, Mapping):
        return {}
    kb = spec.get("kb")
    if not isinstance(kb, Mapping):
        return {}
    image = kb.get("image")
    return dict(image) if isinstance(image, Mapping) else {}


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _backfill_node_meta(node: IrNode, projection: Mapping[str, Any]) -> None:
    """成功回填 IR 节点 meta（§1.18 27 行实态：placeholder=false + minio_key + 宽高/MIME）。"""
    node.meta["placeholder"] = False
    node.meta["minio_key"] = str(projection.get("object_key") or "")
    node.meta["content_type"] = str(projection.get("content_type") or "")
    if projection.get("width") is not None:
        node.meta["width"] = int(projection["width"])
    if projection.get("height") is not None:
        node.meta["height"] = int(projection["height"])


async def backfill_image_placeholders(
    root: IrNode,
    *,
    doc_id: str,
    user_id: str,
    spec: Mapping[str, Any] | None,
    row_store: Any | None = None,
    sandbox_client: Any | None = None,
    sandbox_enabled: bool | None = None,
    relay_origin: str | None = None,
) -> ImageBackfillReport:
    """图片占位回填主入口（零异常逃逸：任何失败都保留占位并计数留痕）。

    - `spec`：Agent Spec 快照 payload（读 `kb.image` 子节；`enabled` 非 true 直接
      返回 `enabled=False` 报告——worker 闸门外的第二道保险）；
    - `sandbox_enabled`：`SANDBOX_ENABLED`（缺省读 settings；测试注入）；
    - `row_store` / `sandbox_client` / `relay_origin`：测试注入缝。
    """
    image_spec = _image_spec(spec)
    if image_spec.get("enabled") is not True:
        return ImageBackfillReport(enabled=False)

    max_images = max(1, _as_int(image_spec.get("max_images_per_doc"), 200))
    max_image_mb = max(1, _as_int(image_spec.get("max_image_mb"), 10))
    sandbox_timeout_s = max(1, _as_int(image_spec.get("sandbox_timeout_s"), 120))

    nodes = collect_image_placeholders(root)
    report = ImageBackfillReport(enabled=True, total=min(len(nodes), max_images))
    if len(nodes) > max_images:
        report.truncated = len(nodes) - max_images
        nodes = nodes[:max_images]
    if not nodes:
        return report

    if sandbox_enabled is None:
        from app.core.config import sandbox_settings

        sandbox_enabled = bool(sandbox_settings.enabled)
    if not sandbox_enabled:
        report.sandbox = "disabled"
        for _node in nodes:
            report.count_failed("sandbox_disabled")
        BusinessLog(
            message="kb 图片回填跳过：SANDBOX_ENABLED=false（占位保留）",
            action="kb_image_backfill",
            entity="kb_document",
            entity_id=doc_id,
        ).warning()
        return report

    store = row_store if row_store is not None else KbImageRowStore()
    prepared: list[tuple[IrNode, str, str]] = []  # (node, row_id, node_id)
    items: list[ImageJobItem] = []
    parent_map = preceding_text_block_map(root)
    for node in nodes:
        image_token = str(node.meta.get("image_token") or "")
        if not _is_valid_image_token(image_token):
            report.count_failed("image_invalid")
            continue
        block_id = _block_id_of(node)
        plaintext, digest = new_ticket()
        expires_at = ticket_expiry(
            datetime.now().astimezone(), sandbox_timeout_s
        ) + timedelta(seconds=_TICKET_READY_MARGIN_S)
        try:
            row_id = await store.prepare(
                doc_id=doc_id,
                node_id=node.id,
                user_id=user_id,
                parent_node_id=parent_map.get(node.id),
                block_id=block_id if _is_block_id(block_id) else _sanitize_block_id(block_id),
                image_token=image_token,
                ticket_hash=digest,
                expires_at=expires_at,
            )
        except Exception as exc:  # noqa: BLE001 —— 行面失败不影响其它图/文档
            BusinessLog(
                message=f"kb 图片行准备失败（{type(exc).__name__}）——保留占位",
                action="kb_image_backfill",
                entity="kb_document",
                entity_id=doc_id,
            ).warning()
            report.count_failed("store_failed")
            continue
        prepared.append((node, row_id, node.id))
        items.append(ImageJobItem(node_id=node.id, ticket=plaintext))

    if not items:
        return report

    client = sandbox_client if sandbox_client is not None else get_image_sandbox_client(
        sandbox_timeout_s
    )
    origin = relay_origin if relay_origin is not None else get_relay_origin()
    try:
        result: ImageJobResult = await client.run_job(
            items,
            relay_origin=origin,
            max_image_mb=max_image_mb,
            long_edge_max=IMAGE_LONG_EDGE_MAX,
        )
    except SandboxJobUnavailable as exc:
        BusinessLog(
            message=f"kb 图片沙箱不可用（{type(exc).__name__}）——占位保留",
            action="kb_image_backfill",
            entity="kb_document",
            entity_id=doc_id,
        ).warning()
        await _fail_all(store, prepared, "sandbox_unavailable", report)
        return report
    except Exception as exc:  # noqa: BLE001 —— 零异常逃逸（作业级失败归不可用）
        BusinessLog(
            message=f"kb 图片作业异常（{type(exc).__name__}）——占位保留",
            action="kb_image_backfill",
            entity="kb_document",
            entity_id=doc_id,
        ).warning()
        await _fail_all(store, prepared, "sandbox_unavailable", report)
        return report

    outcomes: dict[str, ImageJobOutcome] = {
        outcome.node_id: outcome for outcome in result.outcomes
    }
    for node, row_id, node_id in prepared:
        outcome = outcomes.get(node_id)
        if outcome is None:
            await _mark_failed(store, row_id, "store_failed")
            report.count_failed("store_failed")
            continue
        if not outcome.ok:
            reason = outcome.reason or "store_failed"
            await _mark_failed(store, row_id, reason)
            report.count_failed(reason)
            continue
        projection = await store.finalize_dimensions(
            row_id, width=outcome.width, height=outcome.height
        )
        if projection is None:
            await _mark_failed(store, row_id, "store_failed")
            report.count_failed("store_failed")
            continue
        if projection.get("original_object_key") is None:
            report.original_missing += 1
        _backfill_node_meta(node, projection)
        report.stored += 1

    BusinessLog(
        message=(
            f"kb 图片回填完成：total={report.total} stored={report.stored}"
            f" failed={sum(report.failed.values())} truncated={report.truncated}"
            f" original_missing={report.original_missing}"
        ),
        action="kb_image_backfill",
        entity="kb_document",
        entity_id=doc_id,
    ).info()
    return report


def _is_valid_image_token(value: str) -> bool:
    """飞书素材 token 白名单（Security P2-3：非法值记 image_invalid，不再落不可区分态）。"""
    return bool(value) and _IMAGE_TOKEN_RE.match(value) is not None


def _is_block_id(value: str) -> bool:
    """ASCII 字母数字串（≤64）——与服务层 `_BLOCK_ID_CHARS` 同口径（P3 统一）。"""
    return bool(value) and len(value) <= 64 and set(value) <= _BLOCK_ID_CHARS


def _sanitize_block_id(value: str) -> str:
    """非法 block_id 归一（对象键尾段卫生——只留 ASCII 字母数字）。

    P3：不再把所有非法值归一成同名 `"image"`（对象键碰撞风险）——追加短随机后缀
    保证唯一；空值同样 `image{hex8}`。结果保持纯 ASCII 字母数字（服务层校验不炸）。
    """
    cleaned = "".join(ch for ch in value if ch in _BLOCK_ID_CHARS)[:48]
    return f"{cleaned or 'image'}{uuid.uuid4().hex[:8]}"


async def _mark_failed(store: Any, row_id: str, reason: str) -> None:
    try:
        await store.mark_failed(row_id, reason)
    except Exception as exc:  # noqa: BLE001 —— 行面失败不中断其余图
        BusinessLog(
            message=f"kb 图片行失败收口异常（{type(exc).__name__}）——best-effort",
            action="kb_image_backfill",
            entity="kb_image",
            entity_id=row_id,
        ).warning(exc)


async def _fail_all(
    store: Any, prepared: list[tuple[IrNode, str, str]], reason: str, report: ImageBackfillReport
) -> None:
    for _node, row_id, _node_id in prepared:
        await _mark_failed(store, row_id, reason)
        report.count_failed(reason)
