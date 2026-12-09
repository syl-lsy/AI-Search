"""KB 图片中继票据过期清扫（低频兜底 cron；REQ-072/A58，安全 P3-6）。

背景（data-model §1.23 票据状态机）：正常路径下票据在 `lease`/`content` 认领时惰性判读
过期（`decide_ticket_claim`）——超时行收口为 `failed`。但**进程崩溃/重启**可能留下
`pending`/`fetched` 且已过期的票据行（无人触发惰性判读），本任务按 `ticket_expires_at
< now` 批量收口为 `failed`（`fail_reason=download_failed`、票据置 null），幂等可重入。

频率口径（代码常量）：300s 低频兜底（远小于票据 TTL 量级，仅兜崩溃残留窗口）。调度
形态沿 `approval_timeout_sweep.py` 先例（注册进 CRON_TASKS；lifespan 周期循环）。
"""

from datetime import UTC, datetime

from sqlalchemy import update

from app.core.logger import CronLog
from app.db.models.kb_image import KbImage
from app.db.session import get_session_factory

#: 扫描间隔（秒）——低频兜底（崩溃残留票据行，非实时路径）
KB_IMAGE_TICKET_SWEEP_INTERVAL_SECONDS = 300

_TASK_NAME = "kb_image_ticket_sweep"


async def sweep_expired_image_tickets(
    session_factory=None, *, now: datetime | None = None
) -> int:
    """收口全部过期（pending/fetched）票据行 → failed；返回收口行数（幂等）。"""
    now = now or datetime.now(UTC)
    factory = session_factory or get_session_factory()
    async with factory() as session:
        result = await session.execute(
            update(KbImage)
            .where(
                KbImage.status.in_(("pending", "fetched")),
                KbImage.ticket_expires_at.is_not(None),
                KbImage.ticket_expires_at < now,
            )
            .values(
                status="failed",
                fail_reason="download_failed",
                ticket_hash=None,
                ticket_expires_at=None,
            )
        )
        await session.commit()
        count = int(getattr(result, "rowcount", 0) or 0)
    log = CronLog(
        message=f"kb_image_ticket_sweep 完成：收口 {count} 条过期票据行",
        task=_TASK_NAME,
        total=count,
    )
    if count:
        log.info()
    else:
        log.debug()
    return count
