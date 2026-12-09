"""KB 图片服务（REQ-072/A58，KB 图片管线批 2）。

职责（业务在 service、路由层只做转发）：
- **票据签发 / 校验 / 状态机**：32 字节随机、DB 只存 sha256、恒定时间比较、单次
  使用、用途绑定（`lease` 仅 `pending`→`fetched`；`content` 仅 `fetched`→`stored`）、
  TTL=`sandbox_timeout_s+60s`；重放/乱序/过期/跨行/用途错序**一律拒绝且不区分原因**；
  行锁（`SELECT … FOR UPDATE`）+ compare-and-set 防并发双用；
- **中继下载（A3 lease）**：后端持自有 tenant token 换 24h 单文件临时 URL 交沙箱
  （`feishu_client.get_tmp_download_url`），沙箱直连飞书流域名取字节——tenant token
  零入沙箱；
- **中继上传（B2）**：沙箱 `PUT …/content` → 魔数嗅探（前 16 字节）→ 流式
  `put_object`（已知长度）落 MinIO；后端零落盘零解码；字节数/sha256 由后端自计，
  **不采信沙箱清单**；
- **图片代理读取**：归属校验（越权/不存在/非 stored 三态同码 404001）、
  `ETag=sha256`、`Content-Type` 白名单、`nosniff`——交给路由层流式返回。

依赖方向（无环）：`api/internal` → 本 service → `{rag.feishu_client, rag.storage,
db.models}`；**本模块不 import `rag.image_sandbox`**（中继端点对沙箱一侧无感知，
只认票据）。

安全纪律（ARCH §10 R51 / S3~S7）：目标 URL 只由 DB 行 `image_token` + settings 构造
（请求中的任何值都不进目标 URL）；日志零票据零 token（只记 image_id/字节数/异常类名）。
"""

import hashlib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.kb_image import KbImage
from app.exception import NotFoundException
from app.rag.kb_image_ticket import (
    TICKET_PURPOSE_CONTENT,
    TICKET_PURPOSE_LEASE,
    TICKET_PURPOSE_ORIGINAL,
    decide_ticket_claim,
    hash_ticket,
    ticket_expiry,
)

__all__ = [
    "ALLOWED_CONTENT_TYPES",
    "CONTENT_TYPE_BY_EXT",
    "DEFAULT_MAX_IMAGE_MB",
    "EXT_BY_CONTENT_TYPE",
    "GENERIC_CONTENT_TYPE",
    "ImageRead",
    "KbImageService",
    "RELAY_EXTRA_BYTES",
    "image_object_key",
    "original_image_object_key",
    "read_image_limits",
    "sniff_image_type",
]

#: 净化件 MIME 白名单（六值；**SVG 不在白名单**——脚本执行面为零，契约 §1.23）
CONTENT_TYPE_BY_EXT: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "tiff": "image/tiff",
}
EXT_BY_CONTENT_TYPE: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/bmp": "bmp",
    "image/tiff": "tiff",
}
ALLOWED_CONTENT_TYPES: frozenset[str] = frozenset(EXT_BY_CONTENT_TYPE)
GENERIC_CONTENT_TYPE: str = "application/octet-stream"
#: 中继边转发边计数的裕量（契约：超 `max_image_mb + 1MB` 即中断）
RELAY_EXTRA_BYTES: int = 1024 * 1024
DEFAULT_MAX_IMAGE_MB: int = 10
#: block_id 白名单（飞书 block_id 字母数字串——对象键尾段卫生）
_BLOCK_ID_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")


def _validate_block_id(block_id: str) -> None:
    if not block_id or len(block_id) > 64 or not set(block_id) <= _BLOCK_ID_CHARS:
        raise ValueError("block_id 须为字母数字串（≤64）")


def _validate_ext(ext: str) -> str:
    normalized = ext.lstrip(".").lower()
    if normalized not in CONTENT_TYPE_BY_EXT:
        raise ValueError(f"图片扩展名须 ∈ {sorted(set(CONTENT_TYPE_BY_EXT))}：{ext!r}")
    return normalized


def image_object_key(user_id: str, doc_id: str, block_id: str, ext: str) -> str:
    """净化件对象键：`kb/{user_id}/{doc_id}/img/{block_id}.{ext}`（§1.23）。"""
    _validate_block_id(block_id)
    normalized = _validate_ext(ext)
    uuid.UUID(str(user_id))
    uuid.UUID(str(doc_id))
    return f"kb/{user_id}/{doc_id}/img/{block_id}.{normalized}"


def original_image_object_key(user_id: str, doc_id: str, block_id: str, ext: str) -> str:
    """原图对象键：`kb/{user_id}/{doc_id}/img/{block_id}.orig.{ext}`（§1.23，审计用）。"""
    _validate_block_id(block_id)
    normalized = _validate_ext(ext)
    uuid.UUID(str(user_id))
    uuid.UUID(str(doc_id))
    return f"kb/{user_id}/{doc_id}/img/{block_id}.orig.{normalized}"


def sniff_image_type(head: bytes) -> tuple[str, str] | None:
    """魔数嗅探（前 16 字节）→ `(ext, content_type)`；白名单外/不足字节 → None。

    SVG（文本 XML）不命中任何魔数 → None（脚本执行面为零）。后端据此覆盖沙箱声明的
    Content-Type（S6：不采信请求头）。
    """
    if not head:
        return None
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("png", "image/png")
    if head.startswith(b"\xff\xd8\xff"):
        return ("jpg", "image/jpeg")
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return ("gif", "image/gif")
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ("webp", "image/webp")
    if head.startswith(b"BM"):
        return ("bmp", "image/bmp")
    if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*"):
        return ("tiff", "image/tiff")
    return None


def read_image_limits() -> tuple[int, int]:
    """`(max_image_mb, sandbox_timeout_s)`——Agent Spec `kb.image` 快照（缺失回落缺省）。

    P3 收敛：直连 `config_center` 读限值（不再经 pipeline 私有 `_default_spec_payload`
    延迟导入——服务层与配置中心单跳，避免私有函数跨层依赖）。
    """
    from app.config_center import get_asset_center  # noqa: PLC0415 —— 惰性：配置面未装载期不炸
    from app.rag.normalizers.registry import SPEC_DATA_ID  # noqa: PLC0415

    try:
        snapshot = get_asset_center().snapshot(SPEC_DATA_ID)
        spec = dict(snapshot.payload) if snapshot is not None else {}
    except Exception:  # noqa: BLE001 —— 配置面不可用回落契约缺省（灰度安全）
        spec = {}
    image = ((spec.get("kb") or {}).get("image") or {}) if isinstance(spec, dict) else {}
    max_mb = image.get("max_image_mb", DEFAULT_MAX_IMAGE_MB)
    timeout = image.get("sandbox_timeout_s", 120)
    try:
        max_mb_int = int(max_mb)
    except (TypeError, ValueError):
        max_mb_int = DEFAULT_MAX_IMAGE_MB
    try:
        timeout_int = int(timeout)
    except (TypeError, ValueError):
        timeout_int = 120
    return max_mb_int, timeout_int


@dataclass
class ImageRead:
    """图片代理读取结果（路由层流式返回用；`stream()` 关闭响应）。"""

    content_type: str
    etag: str
    size_bytes: int
    response: Any
    chunk_size: int = 64 * 1024

    async def stream(self) -> AsyncIterator[bytes]:
        import asyncio

        try:
            while True:
                chunk = await asyncio.to_thread(self.response.read, self.chunk_size)
                if not chunk:
                    break
                yield chunk
        finally:
            await asyncio.to_thread(self.close)

    def close(self) -> None:
        close = getattr(self.response, "close", None)
        if callable(close):
            close()
        release = getattr(self.response, "release_conn", None)
        if callable(release):
            release()


class _StorageSeam:
    """存储 seam（测试注入假体；生产走 rag.storage 流式通道）。"""

    async def put_stream(
        self, object_key: str, chunks: AsyncIterator[bytes], *, length: int, content_type: str
    ) -> tuple[int, str]:
        from app.rag.storage import put_kb_object_stream

        return await put_kb_object_stream(
            object_key, chunks, length=length, content_type=content_type
        )

    async def open_stream(self, object_key: str) -> Any:
        from app.rag.storage import open_kb_object_stream

        return await open_kb_object_stream(object_key)

    async def remove(self, object_key: str) -> None:
        from app.rag.storage import remove_kb_object

        await remove_kb_object(object_key)


class KbImageService:
    """kb_images 业务服务（请求级 session——service 只 flush/commit 票据状态机）。"""

    def __init__(
        self,
        session: AsyncSession,
        *,
        url_provider: Callable[[str], Awaitable[str]] | None = None,
        storage: Any | None = None,
        max_image_mb: int = DEFAULT_MAX_IMAGE_MB,
        sandbox_timeout_s: int = 120,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._session = session
        self._url_provider = url_provider
        self._storage = storage if storage is not None else _StorageSeam()
        self._max_image_mb = int(max_image_mb)
        self._sandbox_timeout_s = int(sandbox_timeout_s)
        self._now = now or (lambda: datetime.now(UTC))

    # ---- 票据（lease / content 共用行锁 + CAS）----

    async def _claim(self, ticket: str, *, purpose: str) -> KbImage | None:
        """行锁内认领票据；拒绝/过期返回 None（过期行收口为 failed）。"""
        if not ticket or len(ticket) > 128:
            return None
        digest = hash_ticket(ticket)
        row = await self._session.scalar(
            select(KbImage).where(KbImage.ticket_hash == digest).with_for_update()
        )
        decision = decide_ticket_claim(
            row,
            ticket=ticket,
            stored_hash=getattr(row, "ticket_hash", None),
            status=getattr(row, "status", None),
            expires_at=getattr(row, "ticket_expires_at", None),
            purpose=purpose,
            now=self._now(),
        )
        if decision.outcome == "expire" and row is not None:
            await self._fail(row, "download_failed")
            await self._session.commit()
            return None
        if decision.outcome != "claim":
            await self._session.rollback()  # 释放行锁，不改行
            return None
        return row

    async def _fail(self, row: KbImage, reason: str) -> None:
        """失败收口：`failed` 终态 + 票据置 null（票据不可再用于任何用途）。"""
        row.status = "failed"
        row.fail_reason = reason
        row.ticket_hash = None
        row.ticket_expires_at = None
        await self._session.flush()

    async def lease(self, ticket: str) -> str | None:
        """`GET /internal/kb-image/{ticket}/lease`：pending 单次认领 → 换取临时 URL。

        成功翻 `fetched` 并显式 commit（沙箱拿到 URL 后立即 PUT，须先落库——短事务
        例外口径，同 KB worker）；飞书换取失败 → `failed/download_failed`，返回 None
        （端点回 404，不区分原因）。
        """
        row = await self._claim(ticket, purpose=TICKET_PURPOSE_LEASE)
        if row is None:
            return None
        provider = self._url_provider or _default_url_provider
        try:
            url = await provider(row.image_token)
        except Exception:  # noqa: BLE001 —— 只记类名（调用方 warning 面零票据）
            await self._fail(row, "download_failed")
            await self._session.commit()
            return None
        if not isinstance(url, str) or not url.startswith("https://"):
            await self._fail(row, "download_failed")
            await self._session.commit()
            return None
        row.status = "fetched"
        await self._session.commit()
        return url

    async def store_content(
        self, ticket: str, chunks: AsyncIterator[bytes], *, content_length: int
    ) -> bool:
        """`PUT /internal/kb-image/{ticket}/content`：fetched 单次认领 → 流式落 MinIO。

        魔数嗅探定 ext/mime（不采信请求头）；字节数与 sha256 由本服务自计；长度对账
        失败/存储异常 → `failed/store_failed`（或 `image_invalid` 于魔数不符）。
        """
        row = await self._claim(ticket, purpose=TICKET_PURPOSE_CONTENT)
        if row is None:
            return False
        if content_length <= 0 or content_length > self._max_bytes():
            await self._fail(row, "image_invalid")
            await self._session.commit()
            return False
        iterator = chunks.__aiter__()
        head_parts: list[bytes] = []
        head = b""
        try:
            while len(head) < 16:
                try:
                    chunk = await iterator.__anext__()
                except StopAsyncIteration:
                    break
                if not chunk:
                    continue
                head_parts.append(chunk)
                head += chunk
        except Exception:  # noqa: BLE001 —— 断连/读流异常：失败收口（不留 fetched 挂行）
            await self._fail(row, "store_failed")
            await self._session.commit()
            return False
        sniffed = sniff_image_type(head[:16])
        if sniffed is None:
            await self._fail(row, "image_invalid")
            await self._session.commit()
            return False
        ext, content_type = sniffed

        async def _replay() -> AsyncIterator[bytes]:
            for part in head_parts:
                yield part
            async for chunk in iterator:
                yield chunk

        object_key = ""
        try:
            object_key = image_object_key(str(row.user_id), str(row.doc_id), row.block_id, ext)
            total, sha256 = await self._storage.put_stream(
                object_key, _replay(), length=content_length, content_type=content_type
            )
        except Exception:  # noqa: BLE001 —— 存储失败只记类名（无字节/键内容回显）
            await self._fail(row, "store_failed")
            await self._session.commit()
            return False
        if total != content_length or total > self._max_bytes():
            # 长度对账失败：best-effort 删已落对象（不留孤儿——评审 P3）
            await self._best_effort_remove(object_key)
            await self._fail(row, "store_failed")
            await self._session.commit()
            return False
        row.status = "stored"
        row.object_key = object_key
        row.ext = ext
        row.content_type = content_type
        row.size_bytes = total
        row.sha256 = sha256
        row.ticket_hash = None
        row.ticket_expires_at = None
        await self._session.commit()
        return True

    def _max_bytes(self) -> int:
        return self._max_image_mb * 1024 * 1024

    async def _best_effort_remove(self, object_key: str) -> None:
        """best-effort 删除已落对象（长度对账失败/孤儿清理；注入假体无 remove 则跳过）。"""
        remove_fn: Any = getattr(self._storage, "remove", None)
        if remove_fn is None or not object_key:
            return
        try:
            await remove_fn(object_key)
        except Exception:  # noqa: BLE001 —— 清理失败不改变主结果
            pass

    async def store_original(
        self, ticket: str, chunks: AsyncIterator[bytes], *, content_length: int
    ) -> bool:
        """`PUT /internal/kb-image/{ticket}/original`：原图字节落桶（审计用，img-OQ-09）。

        双上传通道（D 项）：脚本先 PUT original（原始字节，仍 `fetched` 态）、再 PUT
        content（净化件 → `stored`）。本方法**不推进状态、不消费票据**（content 仍需
        同一票据）；魔数不符/超限/存储失败 → 返回 False 且**不置 failed**（原图缺失
        不阻断 stored，仅留痕计数）。
        """
        row = await self._claim(ticket, purpose=TICKET_PURPOSE_ORIGINAL)
        if row is None:
            return False
        if content_length <= 0 or content_length > self._max_bytes():
            await self._session.rollback()
            return False
        iterator = chunks.__aiter__()
        head_parts: list[bytes] = []
        head = b""
        try:
            while len(head) < 16:
                try:
                    chunk = await iterator.__anext__()
                except StopAsyncIteration:
                    break
                if not chunk:
                    continue
                head_parts.append(chunk)
                head += chunk
        except Exception:  # noqa: BLE001 —— 断连：释放行锁不置 failed（原图缺失不阻断 stored）
            await self._session.rollback()
            return False
        sniffed = sniff_image_type(head[:16])
        if sniffed is None:
            await self._session.rollback()
            return False
        ext, content_type = sniffed

        async def _replay() -> AsyncIterator[bytes]:
            for part in head_parts:
                yield part
            async for chunk in iterator:
                yield chunk

        object_key = ""
        try:
            object_key = original_image_object_key(
                str(row.user_id), str(row.doc_id), row.block_id, ext
            )
            total, _sha = await self._storage.put_stream(
                object_key, _replay(), length=content_length, content_type=content_type
            )
        except Exception:  # noqa: BLE001 —— 原图失败不置 failed（不阻断 stored）
            await self._session.rollback()
            return False
        if total != content_length or total > self._max_bytes():
            await self._best_effort_remove(object_key)
            await self._session.rollback()
            return False
        row.original_object_key = object_key
        await self._session.commit()
        return True

    # ---- 图片代理读取（用户面）----

    async def open_image(self, image_id: str, *, user_id: str) -> ImageRead:
        """`GET /api/v1/kb/images/{image_id}` 业务：归属 + stored 门 + MinIO 读流。

        404001 三态同码（不存在 / 跨用户 / 非 stored），不泄漏存在性。
        """
        try:
            image_uuid = uuid.UUID(str(image_id))
        except (ValueError, AttributeError, TypeError) as exc:
            raise NotFoundException("资源不存在") from exc
        row = await self._session.get(KbImage, image_uuid)
        if row is None or str(row.user_id) != str(user_id):
            raise NotFoundException("资源不存在")
        if row.status != "stored" or not row.object_key:
            raise NotFoundException("资源不存在")
        try:
            response = await self._storage.open_stream(row.object_key)
        except Exception as exc:  # noqa: BLE001 —— 对象缺失/IO 失败按不存在收口（不泄漏）
            raise NotFoundException("资源不存在") from exc
        content_type = row.content_type
        if content_type not in ALLOWED_CONTENT_TYPES:
            content_type = GENERIC_CONTENT_TYPE
        return ImageRead(
            content_type=content_type,
            etag=row.sha256 or hashlib.sha256(str(row.id).encode("utf-8")).hexdigest(),
            size_bytes=int(row.size_bytes or 0),
            response=response,
        )

    # ---- 票据签发（worker 建行面复用；本批由 rag.image_backfill 直接落行）----

    @staticmethod
    def new_ticket_for(sandbox_timeout_s: int) -> tuple[str, str, datetime]:
        """签发 `(明文, sha256摘要, 过期时刻)`（TTL=sandbox_timeout_s+60s）。"""
        from app.rag.kb_image_ticket import new_ticket

        ticket, digest = new_ticket()
        return ticket, digest, ticket_expiry(datetime.now(UTC), sandbox_timeout_s)


async def _default_url_provider(image_token: str) -> str:
    """生产 URL 供给：飞书 tenant token 换 24h 单文件临时 URL（A3）。"""
    from app.rag.feishu_client import get_default_feishu_client

    return await get_default_feishu_client().get_tmp_download_url(image_token)
