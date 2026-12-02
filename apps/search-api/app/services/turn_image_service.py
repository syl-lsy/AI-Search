"""轮次附图服务（M4 批次 3，REQ-025——data URL 解析校验 → MinIO 落对象 → turn_images
行登记）。

职责边界（api.md §2.1 v1.49 / data-model.md §1.22）：
- `parse_data_url`：data URL 解析校验（纯函数零 IO）——MIME 四值白名单前缀
  （re.IGNORECASE 大小写不敏感匹配明写，F11）+ 解码前预检（不解码拒超限，防解码
  DoS）+ `base64.b64decode(b64, validate=True)` 明写（拒 URL-safe 变体与非 base64
  字符）+ 魔数一致性（魔数定 ext）+ 解码后 ≤5MB 双闸 + sha256 摘要（F12：不去重、
  仅观测）；
- `bind_turn_images`：建轮请求事务内逐张 put（asyncio.to_thread 线程下放——
  object_cleanup.py:63 同款）+ ORM 行登记（position=request 序 0..2）。**对象先于
  记录维持**；第 N 张 put 失败 → best-effort remove_object 回滚已 put 的前 N-1 张
  （F13 防固定漏对象）→ 异常上抛请求失败；put 成功后行插入失败 → 请求回滚、对象
  孤儿 WARN 容忍（object_cleanup.py 治理哲学同源）；
- `list_turn_images` / `get_turn_image` / `load_object_bytes`：读取面（GET §2.14
  与视觉转写装载共用）。

错误码契约形状（api.md §2.1 v1.49 逐字）：
- **415002** = MIME 前缀越界或前缀与魔数不一致（AttachmentUnsupportedTypeException）；
- **413002** = 单张解码后 > 5MB（AttachmentTooLargeException——预检与解码后两闸同码）；
- **400001** = 非法 data URL（解码失败/非字符串/超 3 张——超 3 张由 schema
  max_length 校验既有面承担）；413001/415001 已被 KB 上传占用不复用。

事务边界：bind 在请求事务内只 flush 不 commit（BaseService 铁律；commit 归 get_db
teardown）。SQL 全参数绑定（SQLAlchemy 表达式，零 f-string 拼接）。凭据纪律：端点/
密钥只从 `minio_settings` 单例读取，零打印零落盘。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import importlib
import io
import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import minio_settings
from app.core.logger import BusinessLog
from app.db.models import TurnImage
from app.exception import (
    AttachmentTooLargeException,
    AttachmentUnsupportedTypeException,
    BadRequestException,
    NotFoundException,
)

__all__ = [
    "MAX_IMAGE_BYTES",
    "ParsedImage",
    "bind_turn_images",
    "get_turn_image",
    "get_turn_image_owned",
    "load_object_bytes",
    "list_turn_images",
    "parse_data_url",
]

# 注意：_enforce_decoded_limits 为模块内私有 helper（双闸直测面），不入 __all__

#: 单张解码后硬帽（api.md §2.1 v1.49「单张解码后 ≤5MB」；预检与解码后双闸同值）
MAX_IMAGE_BYTES = 5 * 1024 * 1024

#: MIME 四值白名单 → 扩展名映射（ext 由魔数一致性判定的 MIME 承担，非请求声明值）
_MIME_TO_EXT: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}

#: data URL 前缀（F11：IGNORECASE 大小写不敏感匹配明写——`DATA:IMAGE/PNG;BASE64,`
#: 形态合法，MIME 归一小写后回源存储值）
_DATA_URL_PREFIX_RE = re.compile(
    r"^data:image/(png|jpeg|webp|gif);base64,", re.IGNORECASE
)


@dataclass(frozen=True)
class ParsedImage:
    """单张附图解析产物（bytes + 审计观测面）。"""

    content_type: str  # 归一小写 MIME（存储/回源/视觉转写 data URL 三面同值）
    ext: str  # png|jpg|webp|gif
    data: bytes
    sha256: str  # 解码后原始字节摘要（hex 64；F12 不去重、仅观测）


def _magic_matches(content_type: str, data: bytes) -> bool:
    """魔数一致性（前缀声明与解码字节比对——伪装前缀 415002）：png/jpg/webp/gif。"""
    if content_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if content_type == "image/gif":
        return data.startswith(b"GIF8")
    if content_type == "image/webp":
        # RIFF....WEBP：0-3 = RIFF、8-11 = WEBP（4-7 为文件长度小端，不参与判定）
        return data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP"
    return False


def _enforce_decoded_limits(content_type: str, data: bytes) -> None:
    """解码产物双闸（独立 helper——解码后 >5MB 413002 与魔数一致性 415002）。

    独立成函数的原因：解码后超帽分支在标准 base64 输入下被预检超集覆盖（decoded ≤
    len(b64)*3//4 ≤ 预检界），公网输入**结构性不可达**——独立 helper 供第二道防线
    的直测（预检路径与解码后路径各一，规格 §4.3 验收面）。
    """
    if len(data) > MAX_IMAGE_BYTES:  # 解码后双闸（预检兜底）
        raise AttachmentTooLargeException(
            "附图超过大小上限", detail=f"单张附图解码后超过 {MAX_IMAGE_BYTES} 字节"
        )
    if not _magic_matches(content_type, data):
        raise AttachmentUnsupportedTypeException(
            "不支持的附图类型",
            detail="data URL MIME 前缀与解码魔数不一致",
        )


def parse_data_url(data_url: Any) -> ParsedImage:
    """data URL → ParsedImage（纯函数零 IO；错误码契约见模块 docstring）。

    判定序（F11 明写）：非字符串/前缀不匹配 → 400001；解码前预检
    `len(b64)*3//4 > 5MB` → 413002（不解码拒超限，防解码 DoS）；`b64decode(
    validate=True)` 拒 URL-safe 变体与非 base64 字符——binascii.Error/填充错/
    UnicodeError → 400001；解码后 >5MB → 413002（预检兜底双闸）；魔数不符 →
    415002。
    """
    if not isinstance(data_url, str) or not data_url:
        raise BadRequestException(
            "请求参数错误", detail="images 条目须为 data URL 字符串"
        )
    match = _DATA_URL_PREFIX_RE.match(data_url)
    if match is None:
        # 前缀越界（MIME 白名单四值外/非 data:image 形态）→ 415002
        raise AttachmentUnsupportedTypeException(
            "不支持的附图类型",
            detail="data URL MIME 前缀不在 image/png|jpeg|webp|gif 白名单",
        )
    content_type = f"image/{match.group(1).lower()}"  # 归一小写（IGNORECASE 大写前缀正例）
    b64_part = data_url[match.end() :]
    # 解码前预检：base64 4 字符 → 3 字节，超帽直接 413002 不解码（防解码 DoS，F11）
    if len(b64_part) * 3 // 4 > MAX_IMAGE_BYTES:
        raise AttachmentTooLargeException(
            "附图超过大小上限", detail=f"单张附图解码后超过 {MAX_IMAGE_BYTES} 字节（预检）"
        )
    try:
        data = base64.b64decode(b64_part, validate=True)
    except (binascii.Error, ValueError, UnicodeError) as exc:
        # URL-safe 变体（-_）与非 base64 字符/填充错一律 400001（F1：不归
        # FileUnsupportedTypeException——非法 data URL 走既有校验码域）
        raise BadRequestException(
            "请求参数错误", detail=f"data URL base64 解码失败：{type(exc).__name__}"
        ) from exc
    _enforce_decoded_limits(content_type, data)
    return ParsedImage(
        content_type=content_type,
        ext=_MIME_TO_EXT[content_type],
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
    )


def turn_image_object_key(user_id: str, turn_id: str, image_id: str, ext: str) -> str:
    """MinIO 对象键（data-model.md §1.22）：`turns/{user_id}/{turn_id}/{image_id}.{ext}`。

    复用 bucket_snapshot 桶（零新桶零 compose 变更）；ext 来自白名单映射
    （parse_data_url 产物），无路径分隔面。
    """
    return f"turns/{user_id}/{turn_id}/{image_id}.{ext}"


def _default_client_factory() -> Any:
    """MinIO 客户端惰性构造（object_cleanup._default_client_factory 同款：SDK
    运行期 importlib 解析——缺 SDK 由调用方 WARN 分支兜）。"""
    minio = importlib.import_module("minio")
    return minio.Minio(
        minio_settings.endpoint,
        access_key=minio_settings.access_key.get_secret_value(),
        secret_key=minio_settings.secret_key.get_secret_value(),
        secure=minio_settings.secure,
    )


def _put_object_bytes(client: Any, bucket: str, object_key: str, data: bytes, content_type: str) -> None:
    """同步 put（调用方 to_thread 下放；桶缺失自兜建桶——rag/storage 同款竞态容忍）。"""
    if not client.bucket_exists(bucket):
        try:
            client.make_bucket(bucket)
        except Exception as exc:  # noqa: BLE001 —— 桶已被并发方建成为常态
            message = str(getattr(exc, "code", "") or type(exc).__name__)
            if "BucketAlready" not in message:
                raise
    client.put_object(
        bucket,
        object_key,
        io.BytesIO(data),
        length=len(data),
        content_type=content_type,
    )


def _remove_object(client: Any, bucket: str, object_key: str) -> None:
    """同步 remove（F13 回滚通道）。"""
    client.remove_object(bucket, object_key)


def _get_object_bytes(client: Any, bucket: str, object_key: str) -> bytes:
    """同步全量读取（调用方 to_thread 下放）。"""
    response = client.get_object(bucket, object_key)
    try:
        return response.read()
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()
        release = getattr(response, "release_conn", None)
        if callable(release):
            release()


async def bind_turn_images(
    db: AsyncSession,
    *,
    user_id: str,
    turn_id: str,
    images: list[str],
    client_factory: Any | None = None,
) -> None:
    """逐张 parse → put → turn_images 行登记（建轮请求事务内；只 flush 不 commit）。

    - position=request 序 0..2（schema max_length=3 既有面 + DB 侧
      uq_turn_images_turn_position 唯一守卫双保险）；F15 注记：bind 在请求事务内
      逐张串行 put，thread 级串行不受影响；
    - **对象先于记录维持**：第 N 张 put 失败 → best-effort remove 前 N-1 张已 put
      对象（F13 防固定漏对象）→ 原异常上抛（请求整体失败）；
    - put 成功后行插入失败：请求回滚（get_db teardown）、对象孤儿 WARN 容忍
      （object_cleanup.py 治理哲学同源）。
    """
    factory = client_factory or _default_client_factory
    bucket = minio_settings.bucket_snapshot
    client = await asyncio.to_thread(factory)
    parsed: list[ParsedImage] = [parse_data_url(data_url) for data_url in images]
    put_keys: list[str] = []
    try:
        for position, item in enumerate(parsed):
            # {image_id}=行 id：行 id 在 put 前先定（键契约 §1.22；
            # 逐张独立 id，同轮 position 唯一由 DB 侧 UNIQUE 承担）
            row_id = uuid.uuid4()
            object_key = turn_image_object_key(user_id, turn_id, str(row_id), item.ext)
            await asyncio.to_thread(
                _put_object_bytes, client, bucket, object_key, item.data, item.content_type
            )
            put_keys.append(object_key)
            db.add(
                TurnImage(
                    id=row_id,
                    turn_id=uuid.UUID(turn_id),
                    user_id=uuid.UUID(user_id),
                    position=position,
                    content_type=item.content_type,
                    ext=item.ext,
                    object_key=object_key,
                    size_bytes=len(item.data),
                    sha256=item.sha256,
                )
            )
    except Exception:
        # 第 N 张 put 失败：best-effort 回滚已 put 的全部对象（F13）后原样上抛
        await _rollback_put_objects(client, bucket, put_keys)
        raise
    await db.flush()


async def _rollback_put_objects(client: Any, bucket: str, put_keys: list[str]) -> None:
    """F13 回滚通道：逐个 best-effort remove 已 put 对象；失败只 WARN 不掩盖原异常。"""
    for key in put_keys:
        try:
            await asyncio.to_thread(_remove_object, client, bucket, key)
        except Exception as exc:  # noqa: BLE001 —— 回滚失败容忍（孤儿 WARN）
            BusinessLog(
                message=f"附图对象回滚删除失败（孤儿容忍，F13）：key 段={key.rsplit('/', 1)[-1]} {type(exc).__name__}",
                action="附图对象清理",
                entity="turn_image",
                entity_id=key.rsplit("/", 2)[-2] if "/" in key else "-",
            ).warning()


async def list_turn_images(db: AsyncSession, turn_id: str) -> list[TurnImage]:
    """该轮全部附图行（position 升序；TurnRunner 前置步骤恒查一次与 §2.5 投影共用）。"""
    stmt = (
        select(TurnImage)
        .where(TurnImage.turn_id == uuid.UUID(turn_id))
        .order_by(TurnImage.position.asc())
    )
    return list((await db.scalars(stmt)).all())


async def get_turn_image(db: AsyncSession, turn_id: str, image_id: str) -> TurnImage | None:
    """按 (turn_id, image_id) 取行（无行 None）。"""
    stmt = select(TurnImage).where(
        TurnImage.turn_id == uuid.UUID(turn_id),
        TurnImage.id == uuid.UUID(image_id),
    )
    return (await db.scalars(stmt)).first()


async def get_turn_image_owned(
    db: AsyncSession, *, turn_id: str, image_id: str, user_id: str
) -> TurnImage:
    """§2.14 读取面归属双校验：turn 归属（id+user）+ 行 user_id 二次核对——
    任一不满足统一 404001 不泄漏存在性（非法 UUID 同码）。"""
    from app.db.models import Turn

    try:
        turn_uuid = uuid.UUID(turn_id)
        image_uuid = uuid.UUID(image_id)
        user_uuid = uuid.UUID(user_id)
    except ValueError as exc:
        raise NotFoundException(
            "轮次不存在", detail=f"非法 turn/image/user id：{turn_id!r}"
        ) from exc
    turn = (
        await db.scalars(
            select(Turn.id).where(Turn.id == turn_uuid, Turn.user_id == user_uuid)
        )
    ).first()
    if turn is None:
        raise NotFoundException(
            "轮次不存在", detail=f"turn_id={turn_id} 不存在或不属于当前用户"
        )
    row = (
        await db.scalars(
            select(TurnImage).where(
                TurnImage.id == image_uuid,
                TurnImage.turn_id == turn_uuid,
                TurnImage.user_id == user_uuid,
            )
        )
    ).first()
    if row is None:
        raise NotFoundException(
            "轮次不存在", detail=f"image_id={image_id} 不存在或不属于当前轮次"
        )
    return row


async def load_object_bytes(object_key: str, *, client_factory: Any | None = None) -> bytes:
    """bucket_snapshot 桶全量读取（§2.14 回源与视觉转写装载共用；to_thread 下放）。"""
    factory = client_factory or _default_client_factory
    client = await asyncio.to_thread(factory)
    return await asyncio.to_thread(
        _get_object_bytes, client, minio_settings.bucket_snapshot, object_key
    )
