"""unit 层：turn_image_service（M4 批次 3，REQ-025——data URL 解析校验/对象落储/
行登记；规格 §4.3 验收面全量）。

钉住的语义：四 MIME 正反例 + 魔数伪装反例（png 前缀+gif 魔数=415002）+ >5MB 双闸
（预检路径与解码后路径各一）+ URL-safe base64 变体=400001 + 大写 DATA: 前缀正例
（F11 IGNORECASE）+ bind 中途 put 失败回滚（前 N-1 对象已删，F13）+ 对象先于记录
维持。错误码契约形状（api.md §2.1 v1.49）：415002=MIME 越界或前缀与魔数不符、
413002=解码后 >5MB、400001=非法 data URL（解码失败/非字符串）——413001/415001
已被 KB 上传占用不复用。MinIO 面 unit 全假体（client_factory 注入），真对象面归
integration。
"""

import base64
import hashlib
from typing import Any

import pytest

from app.exception import (
    AttachmentTooLargeException,
    AttachmentUnsupportedTypeException,
    BadRequestException,
)
from app.db.models import TurnImage
from app.services import turn_image_service


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _data_url(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{_b64(data)}"


# ---- 魔数样张（真实文件头）----

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
GIF_MAGIC = b"GIF89a"
WEBP_MAGIC = b"RIFF\x24\x00\x00\x00WEBP"


class _FakeMinioClient:
    """MinIO 客户端假体：记录 put/remove 调用面；put 可按序注入失败。"""

    def __init__(self, *, put_fail_at: int | None = None) -> None:
        self.put_calls: list[tuple[str, bytes, str]] = []
        self.remove_calls: list[str] = []
        self.bucket_exists_called = 0
        self._put_fail_at = put_fail_at  # 第 N 个 put（1-based）抛错

    def bucket_exists(self, bucket: str) -> bool:
        self.bucket_exists_called += 1
        return True

    def put_object(self, bucket: str, key: str, stream: Any, length: int, content_type: str) -> None:
        if self._put_fail_at is not None and len(self.put_calls) + 1 == self._put_fail_at:
            raise RuntimeError("minio put boom")
        self.put_calls.append((key, stream.read(), content_type))

    def remove_object(self, bucket: str, key: str) -> None:
        self.remove_calls.append(key)


class _FakeSession:
    """bind 行登记假体：add 记录 + flush 记录（只 flush 不 commit 断言面）。"""

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.flushes = 0
        self.commits = 0

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        self.flushes += 1

    async def commit(self) -> None:  # pragma: no cover —— 铁律断言面：不应被调用
        self.commits += 1


# ---- parse_data_url：四 MIME 正例 ----


@pytest.mark.parametrize(
    ("mime", "magic", "ext"),
    [
        ("image/png", PNG_MAGIC, "png"),
        ("image/jpeg", JPEG_MAGIC, "jpg"),
        ("image/gif", GIF_MAGIC, "gif"),
        ("image/webp", WEBP_MAGIC, "webp"),
    ],
)
def test_parse_accepts_four_mime_whitelist(mime: str, magic: bytes, ext: str) -> None:
    parsed = turn_image_service.parse_data_url(_data_url(mime, magic))
    assert parsed.content_type == mime
    assert parsed.ext == ext
    assert parsed.data == magic
    assert parsed.sha256 == hashlib.sha256(magic).hexdigest()


def test_parse_accepts_uppercase_data_prefix() -> None:
    """F11：IGNORECASE 大小写不敏感匹配明写——大写 `DATA:` 前缀正例。"""
    parsed = turn_image_service.parse_data_url(
        f"DATA:IMAGE/PNG;BASE64,{_b64(PNG_MAGIC)}"
    )
    assert parsed.content_type == "image/png"  # 归一小写回源
    assert parsed.ext == "png"


# ---- 415002：前缀越界 + 魔数伪装 ----


def test_parse_rejects_mime_outside_whitelist_with_415002() -> None:
    with pytest.raises(AttachmentUnsupportedTypeException) as exc_info:
        turn_image_service.parse_data_url(_data_url("image/bmp", PNG_MAGIC))
    assert exc_info.value.__class__.__name__ == "AttachmentUnsupportedTypeException"


def test_parse_rejects_non_data_url_with_415002() -> None:
    with pytest.raises(AttachmentUnsupportedTypeException):
        turn_image_service.parse_data_url("data:text/html;base64,PGgxPjwvaDE+")


def test_parse_rejects_mime_magic_mismatch_with_415002() -> None:
    """png 前缀 + gif 魔数 = 415002（魔数定 ext，前缀声明不可信）。"""
    with pytest.raises(AttachmentUnsupportedTypeException):
        turn_image_service.parse_data_url(_data_url("image/png", GIF_MAGIC))


def test_parse_rejects_webp_truncated_container_with_415002() -> None:
    """RIFF 头但 8-11 非 WEBP → 魔数不一致（容器伪装）。"""
    with pytest.raises(AttachmentUnsupportedTypeException):
        turn_image_service.parse_data_url(_data_url("image/webp", b"RIFF\x00\x00\x00\x00JPEG"))


# ---- 413002：预检与解码后双闸 ----


def test_parse_rejects_oversize_in_precheck_without_decoding() -> None:
    """预检路径：len(b64)*3//4 > 5MB 直接 413002 不解码（防解码 DoS，F11）。
    巨大 base64 串（非 base64 字符混入也不解码——预检先行）。"""
    huge_b64 = "A" * (4 * turn_image_service.MAX_IMAGE_BYTES // 3 + 4096)
    with pytest.raises(AttachmentTooLargeException):
        turn_image_service.parse_data_url(f"data:image/png;base64,{huge_b64}")


def test_parse_rejects_oversize_after_decode() -> None:
    """解码后路径（第二道闸直测）：decoded > MAX → 413002（预检兜底双闸——
    标准 base64 输入下 decoded ≤ 预检界，公网输入结构性不可达，故对独立 helper
    `_enforce_decoded_limits` 直测第二道闸）。"""
    oversized = b"\x89PNG\r\n\x1a\n" + b"\x00" * turn_image_service.MAX_IMAGE_BYTES
    with pytest.raises(AttachmentTooLargeException):
        turn_image_service._enforce_decoded_limits("image/png", oversized)


def test_parse_precheck_edge_does_not_kill_legal_payload() -> None:
    """预检贴边不误杀：预检界（len*3//4）恰 = MAX 的合法样张放行（decoded=MAX−2）。

    规格公式（F11）`len(b64)*3//4 > MAX` 的贴边窗口（≤2 字节 padding 差）内
    decoded==MAX 形态会被预检误拒——为规格公式固有取舍，本测钉放行侧边界。"""
    data = b"\x89PNG\r\n\x1a\n" + b"\x00" * (turn_image_service.MAX_IMAGE_BYTES - 10)
    encoded = base64.b64encode(data).decode()
    assert len(encoded) * 3 // 4 <= turn_image_service.MAX_IMAGE_BYTES
    parsed = turn_image_service.parse_data_url(_data_url("image/png", data))
    assert len(parsed.data) == len(data)


# ---- 400001：非法 data URL ----


def test_parse_rejects_non_string_with_400001() -> None:
    with pytest.raises(BadRequestException):
        turn_image_service.parse_data_url(12345)  # type: ignore[arg-type]


def test_parse_rejects_urlsafe_base64_variant_with_400001() -> None:
    """URL-safe 变体（-_）validate=True 拒收 → 400001（F11 明写）。
    样张选含 0xFF/0xE9/0xAB 字节——标准 base64 产 `/+`、URL-safe 变体产 `_-`，
    两种形态可构造（非空转 skip 面）。"""
    payload = PNG_MAGIC + b"\xff\xe9\xab"
    urlsafe = base64.urlsafe_b64encode(payload).decode()
    assert "-" in urlsafe or "_" in urlsafe  # URL-safe 字符在场（变体确实不同）
    with pytest.raises(BadRequestException):
        turn_image_service.parse_data_url(f"data:image/png;base64,{urlsafe}")
    # 对照：标准字母表同字节合法通过（差异只在 -_ 字符——validate=True 的拒收面）
    standard = base64.b64encode(payload).decode()
    parsed = turn_image_service.parse_data_url(f"data:image/png;base64,{standard}")
    assert parsed.data == payload


def test_parse_rejects_invalid_base64_chars_with_400001() -> None:
    with pytest.raises(BadRequestException):
        turn_image_service.parse_data_url("data:image/png;base64,!!!!not-base64!!!")


def test_parse_rejects_bad_padding_with_400001() -> None:
    with pytest.raises(BadRequestException):
        turn_image_service.parse_data_url("data:image/png;base64,QQ=")


# ---- bind_turn_images：对象先于记录 / F13 回滚 / 只 flush 不 commit ----


async def test_bind_puts_objects_then_registers_rows_in_order() -> None:
    client = _FakeMinioClient()
    session = _FakeSession()
    await turn_image_service.bind_turn_images(
        session,
        user_id="00000000-0000-4000-8000-000000000001",
        turn_id="0b1f3a2e-0000-4000-8000-000000000001",
        images=[
            _data_url("image/png", PNG_MAGIC),
            _data_url("image/gif", GIF_MAGIC),
        ],
        client_factory=lambda: client,
    )
    # 对象先于记录：两张 put 全成功、两行登记、position=request 序
    assert len(client.put_calls) == 2
    assert [row.position for row in session.added] == [0, 1]
    assert [row.content_type for row in session.added] == ["image/png", "image/gif"]
    for row, (key, data, content_type) in zip(session.added, client.put_calls):
        assert key == turn_image_service.turn_image_object_key(
            "00000000-0000-4000-8000-000000000001",
            "0b1f3a2e-0000-4000-8000-000000000001",
            str(row.id),
            row.ext,
        )
        assert key.startswith("turns/00000000-0000-4000-8000-000000000001/")
        assert data in (PNG_MAGIC, GIF_MAGIC)
        assert content_type == row.content_type
        assert row.turn_id is not None and row.sha256 == hashlib.sha256(data).hexdigest()
    assert session.flushes >= 1 and session.commits == 0  # 只 flush 不 commit


async def test_bind_put_failure_rolls_back_previous_objects() -> None:
    """F13：第 2 张 put 失败 → 前 1 张已 put 对象被 best-effort remove → 原异常上抛。"""
    client = _FakeMinioClient(put_fail_at=2)
    session = _FakeSession()
    with pytest.raises(RuntimeError, match="minio put boom"):
        await turn_image_service.bind_turn_images(
            session,
            user_id="00000000-0000-4000-8000-000000000001",
            turn_id="0b1f3a2e-0000-4000-8000-000000000001",
            images=[
                _data_url("image/png", PNG_MAGIC),
                _data_url("image/gif", GIF_MAGIC),
                _data_url("image/jpeg", JPEG_MAGIC),
            ],
            client_factory=lambda: client,
        )
    assert len(client.put_calls) == 1  # 第 2 张失败未记录
    assert len(client.remove_calls) == 1  # 前 1 张已回滚删除（F13）
    assert session.commits == 0  # 只 flush 不 commit——失败行随请求事务回滚丢弃
    assert session.flushes == 0  # 失败路径未到 flush（真库零行残留，integration 面佐证）


async def test_bind_parse_failure_fails_before_any_put() -> None:
    """解析全先于 put：第 3 张非法 → 零 put 零行（请求零副作用）。"""
    client = _FakeMinioClient()
    session = _FakeSession()
    with pytest.raises(AttachmentUnsupportedTypeException):
        await turn_image_service.bind_turn_images(
            session,
            user_id="00000000-0000-4000-8000-000000000001",
            turn_id="0b1f3a2e-0000-4000-8000-000000000001",
            images=[
                _data_url("image/png", PNG_MAGIC),
                _data_url("image/png", PNG_MAGIC),
                _data_url("image/bmp", PNG_MAGIC),  # 前缀越界
            ],
            client_factory=lambda: client,
        )
    assert client.put_calls == [] and client.remove_calls == [] and session.added == []


def test_turn_image_object_key_shape() -> None:
    key = turn_image_service.turn_image_object_key(
        "u", "t", "i", "png"
    )
    assert key == "turns/u/t/i.png"
