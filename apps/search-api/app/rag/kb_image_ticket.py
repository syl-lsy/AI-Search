"""KB 图片中继票据原语（REQ-072/A58，KB 图片管线批 2）。

**只含纯函数**（随机生成 / 摘要 / 恒定时间比较 / TTL 公式 / 用途绑定判定）——票据
的**状态机与行锁**在 `services/kb_image_service.py`（DB 面）。本模块被两侧复用：
- `services.kb_image_service`（lease / content 校验，依赖方向 services → rag 合法）；
- `rag.image_backfill`（签发票据落行，rag 内部 import）。

安全纪律（契约 data-model §1.23 / ARCH §10 R51）：
- 32 字节随机（`secrets.token_urlsafe`），DB **只存 sha256**，不存明文；
- 比较用 `hmac.compare_digest`（恒定时间）；
- 失效/已用/跨行/用途错序**一律拒绝且不区分原因**（调用方只拿 bool/None）；
- 票据明文零入日志、零入异常 message。
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

#: 票据随机字节数（契约 §3 代码常量：32 字节随机）
TICKET_RANDOM_BYTES: int = 32
#: 票据 TTL 裕量（契约：`sandbox_timeout_s + 60s`，代码常量公式非 Nacos 键）
TICKET_TTL_MARGIN_S: int = 60

#: 用途绑定状态（data-model §1.23）：
#: `lease` 仅 `pending` 可用一次 → 翻 `fetched`；`content` 仅 `fetched` 可用一次 → 翻 `stored`；
#: `original` 仅 `fetched` 可用（双上传通道先 original 后 content；原图不推进状态、不消费票据）。
TICKET_PURPOSE_LEASE = "lease"
TICKET_PURPOSE_CONTENT = "content"
TICKET_PURPOSE_ORIGINAL = "original"

#: 各用途的准入状态（用途错序 → 拒绝；不区分原因）
PURPOSE_ALLOWED_STATUS: dict[str, str] = {
    TICKET_PURPOSE_LEASE: "pending",
    TICKET_PURPOSE_CONTENT: "fetched",
    TICKET_PURPOSE_ORIGINAL: "fetched",
}

#: 票据长度上限（防御性输入卫：32 字节 url-safe ≈ 43 字符；超长直接拒绝）
TICKET_MAX_CHARS: int = 128


def new_ticket() -> tuple[str, str]:
    """生成票据：返回 `(明文, sha256 摘要)`。明文只交给沙箱任务清单，不落 DB。"""
    ticket = secrets.token_urlsafe(TICKET_RANDOM_BYTES)
    return ticket, hash_ticket(ticket)


def hash_ticket(ticket: str) -> str:
    """票据摘要（`sha256(utf-8)` hex；DB `ticket_hash char(64)`）。"""
    return hashlib.sha256(ticket.encode("utf-8")).hexdigest()


def ticket_matches(ticket: str, stored_hash: str | None) -> bool:
    """恒定时间比较（`hmac.compare_digest`）；空票据/空摘要一律 False。"""
    if not ticket or not stored_hash:
        return False
    if len(ticket) > TICKET_MAX_CHARS:
        return False
    try:
        return hmac.compare_digest(hash_ticket(ticket), stored_hash)
    except (TypeError, ValueError):
        return False


def ticket_expiry(now: datetime, sandbox_timeout_s: int) -> datetime:
    """票据过期时刻 = now + sandbox_timeout_s + 60s（契约代码常量公式）。"""
    return now + timedelta(seconds=int(sandbox_timeout_s) + TICKET_TTL_MARGIN_S)


class TicketClaim:
    """票据认领判定结果（纯逻辑，服务层据其决定是否推进状态机）。"""

    __slots__ = ("outcome", "row")

    def __init__(self, outcome: str, row: object | None = None) -> None:
        self.outcome = outcome  # "claim" | "reject" | "expire"
        self.row = row


def decide_ticket_claim(
    row: object | None,
    *,
    ticket: str,
    stored_hash: str | None,
    status: str | None,
    expires_at: datetime | None,
    purpose: str,
    now: datetime,
) -> TicketClaim:
    """票据认领判定（重放 / 乱序 / 跨行 / 用途错序 / 过期 全部拒绝，不区分原因）。

    - `row is None` 或摘要不匹配 → `reject`（跨行/伪造/已置 null 终态）；
    - 用途与状态不配（lease 要 pending、content 要 fetched）→ `reject`（重放/乱序）；
    - 过期（`expires_at <= now`）→ `expire`（调用方收口为 failed，不泄漏原因）；
    - 通过 → `claim`（调用方在行锁内推进状态）。
    """
    if row is None or not ticket_matches(ticket, stored_hash):
        return TicketClaim("reject")
    expected = PURPOSE_ALLOWED_STATUS.get(purpose, "")
    if not expected or status != expected:
        return TicketClaim("reject")
    if expires_at is None or expires_at <= now:
        return TicketClaim("expire", row)
    return TicketClaim("claim", row)
