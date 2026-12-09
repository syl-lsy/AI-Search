"""unit：KB 图片中继票据原语与认领判定（REQ-072/A58，KB 图片管线批 2）。

钉住的语义（data-model.md §1.23 票据状态机与用途绑定 + ARCH §10 R51）：
- 32 字节随机、DB 只存 sha256、恒定时间比较；
- `lease` 仅 `pending` 可用一次；`content` 仅 `fetched` 可用一次；
- 重放 / 乱序（用途错序）/ 跨行（摘要不匹配）/ 过期 **全部拒绝且不区分原因**；
- TTL = `sandbox_timeout_s + 60s`（代码常量公式）。
"""

from datetime import UTC, datetime, timedelta

from app.rag.kb_image_ticket import (
    TICKET_MAX_CHARS,
    TICKET_PURPOSE_CONTENT,
    TICKET_PURPOSE_LEASE,
    TICKET_RANDOM_BYTES,
    TICKET_TTL_MARGIN_S,
    decide_ticket_claim,
    hash_ticket,
    new_ticket,
    ticket_expiry,
    ticket_matches,
)

_NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def test_ticket_constants_pin_contract_values() -> None:
    """契约代码常量：32 字节随机、TTL 裕量 60s、用途绑定的准入状态。"""
    assert TICKET_RANDOM_BYTES == 32
    assert TICKET_TTL_MARGIN_S == 60
    assert TICKET_PURPOSE_LEASE == "lease"
    assert TICKET_PURPOSE_CONTENT == "content"


def test_new_ticket_is_random_and_hash_is_sha256_hex() -> None:
    first, first_hash = new_ticket()
    second, second_hash = new_ticket()
    assert first != second  # 随机性
    assert len(first_hash) == 64 and all(c in "0123456789abcdef" for c in first_hash)
    assert first_hash == hash_ticket(first)  # 摘要自第一性
    assert len(first) <= TICKET_MAX_CHARS


def test_ticket_matches_constant_time_semantics() -> None:
    ticket, digest = new_ticket()
    assert ticket_matches(ticket, digest) is True
    assert ticket_matches(ticket + "x", digest) is False  # 错票据
    assert ticket_matches("", digest) is False
    assert ticket_matches(ticket, None) is False
    assert ticket_matches("a" * (TICKET_MAX_CHARS + 1), digest) is False  # 超长输入卫


def test_ticket_expiry_formula() -> None:
    assert ticket_expiry(_NOW, 120) == _NOW + timedelta(seconds=180)
    assert ticket_expiry(_NOW, 30) == _NOW + timedelta(seconds=90)


def _claim(
    *,
    row: object | None = object(),
    ticket: str = "T",
    stored_hash: str | None = None,
    status: str | None = "pending",
    expires_at: datetime | None = _NOW + timedelta(seconds=60),
    purpose: str = TICKET_PURPOSE_LEASE,
) -> str:
    if stored_hash is None and ticket != "":
        stored_hash = hash_ticket(ticket)
    return decide_ticket_claim(
        row,
        ticket=ticket,
        stored_hash=stored_hash,
        status=status,
        expires_at=expires_at,
        purpose=purpose,
        now=_NOW,
    ).outcome


def test_claim_lease_requires_pending_and_valid_ticket() -> None:
    assert _claim() == "claim"
    assert _claim(status="fetched") == "reject"  # 重放
    assert _claim(status="stored") == "reject"
    assert _claim(status="failed") == "reject"
    assert _claim(stored_hash=hash_ticket("other")) == "reject"  # 跨行/伪造
    assert _claim(row=None) == "reject"  # 行不存在/摘要已置 null


def test_claim_content_requires_fetched_and_rejects_out_of_order() -> None:
    assert (
        _claim(status="fetched", purpose=TICKET_PURPOSE_CONTENT) == "claim"
    )
    assert _claim(status="pending", purpose=TICKET_PURPOSE_CONTENT) == "reject"  # 乱序（未 lease 先 PUT）
    assert _claim(status="stored", purpose=TICKET_PURPOSE_CONTENT) == "reject"  # 重放


def test_claim_expired_ticket_never_claims() -> None:
    expired = _NOW - timedelta(seconds=1)
    assert _claim(expires_at=expired) == "expire"
    assert _claim(expires_at=_NOW) == "expire"  # 边界：等于即过期
    assert _claim(expires_at=None) == "expire"  # 缺失过期时刻=不可用


def test_claim_unknown_purpose_rejects() -> None:
    assert _claim(purpose="other") == "reject"
