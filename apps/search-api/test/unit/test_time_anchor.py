"""unit 层：实时时间锚生成器（REQ-078 S1——`app/agent/context/time_anchor.py`）。

钉住的语义：
- **固定时钟确定性**：`now` 可注入——日期/中文星期/时刻/时区四成分逐字断言；
- **跨时区换算**：同一绝对时刻在目标时区（UTC / Asia/Shanghai）的日期与星期正确换算
  （aware datetime 走 astimezone；naive datetime 按配置时区补 tzinfo）；
- **非法时区回落 + 告警**：zoneinfo 解析失败回落 Asia/Shanghai，并走项目日志体系
  （AgentLog WARNING，loguru 捕获）——不散落 print；解析结果进程内缓存（同值只告警一次）；
- **格式稳定性**：单行、分钟粒度、正则全匹配钉死声明句（提示词侧锚定文本唯一事实源）。
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.agent.context import time_anchor
from app.agent.context.time_anchor import render_time_block

_ANCHOR_PREFIX = "【系统注入·当前时间】"
_ANCHOR_TAIL = (
    '——"今天/现在/最近/最新/下周一"等相对时间表达一律以该时间为基准推算，'
    "不要凭训练记忆猜测当前日期。"
)


def _use_timezone(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """替换 settings 单例为固定时区（渲染每调用读取，单测注入面）。"""
    monkeypatch.setattr(time_anchor, "common_settings", SimpleNamespace(timezone=name))


@pytest.fixture(autouse=True)
def _clear_tz_cache() -> None:
    """时区解析 lru_cache 逐用例清空（防用例间缓存污染与告警计数串扰）。"""
    time_anchor._resolve_timezone.cache_clear()
    yield
    time_anchor._resolve_timezone.cache_clear()


def test_render_time_block_fixed_clock_all_components(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """固定时钟（naive datetime 按配置时区解释）：日期/星期/时刻/时区逐字断言。"""
    _use_timezone(monkeypatch, "Asia/Shanghai")
    fixed = datetime(2026, 12, 24, 21, 30, 45)  # 2026-12-24 星期四

    block = render_time_block(lambda: fixed)

    assert block == (
        f"{_ANCHOR_PREFIX}2026-12-24 星期四 21:30（Asia/Shanghai）{_ANCHOR_TAIL}"
    )
    assert "\n" not in block  # 单行契约
    assert "45" not in block  # 分钟粒度（秒不入锚）


def test_render_time_block_aware_datetime_converted_to_configured_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """aware datetime 走 astimezone：UTC 18:30 → Asia/Shanghai 次日 02:30（跨日+星期换）。"""
    _use_timezone(monkeypatch, "Asia/Shanghai")
    fixed = datetime(2026, 12, 24, 18, 30, tzinfo=timezone.utc)  # 上海为 12-25 周五 02:30

    block = render_time_block(lambda: fixed)

    assert "2026-12-25 星期五 02:30（Asia/Shanghai）" in block


def test_render_time_block_utc_configuration_uses_target_timezone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """配置 UTC 时区：同一绝对时刻按 UTC 渲染（日期与星期均按目标时区计算）。"""
    _use_timezone(monkeypatch, "UTC")
    fixed = datetime(2026, 12, 24, 18, 30, tzinfo=timezone.utc)

    block = render_time_block(lambda: fixed)

    assert block.startswith(f"{_ANCHOR_PREFIX}2026-12-24 星期四 18:30（UTC）——")


def test_render_time_block_naive_datetime_interpreted_in_configured_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """naive datetime 视为配置时区本地时间（不二次换算——测试注入形态）。"""
    _use_timezone(monkeypatch, "America/New_York")
    fixed = datetime(2026, 12, 24, 21, 30)  # 2026-12-24 星期四

    block = render_time_block(lambda: fixed)

    assert "2026-12-24 星期四 21:30（America/New_York）" in block


def test_render_time_block_invalid_timezone_falls_back_and_warns_once(
    monkeypatch: pytest.MonkeyPatch, log_records: list[dict]
) -> None:
    """非法时区名：回落 Asia/Shanghai + AgentLog WARNING；缓存使命中同值只告警一次。"""
    _use_timezone(monkeypatch, "Not/A_Real_Zone")
    fixed = datetime(2026, 12, 24, 21, 30, tzinfo=ZoneInfo("Asia/Shanghai"))

    first = render_time_block(lambda: fixed)
    second = render_time_block(lambda: fixed)

    assert "（Asia/Shanghai）" in first
    assert first == second
    warnings = [
        record
        for record in log_records
        if record["level"].name == "WARNING"
        and "TIMEZONE" in record["message"]
        and "Asia/Shanghai" in record["message"]
    ]
    assert len(warnings) == 1, f"非法时区应告警恰一次（缓存去重），实测 {len(warnings)}"
    assert warnings[0]["extra"].get("graph") == "context"
    assert warnings[0]["extra"].get("node") == "time_anchor"


def test_render_time_block_empty_timezone_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """空值配置（TIMEZONE= 空串）→ 同样回落缺省时区。"""
    _use_timezone(monkeypatch, "")
    fixed = datetime(2026, 12, 24, 21, 30)

    block = render_time_block(lambda: fixed)

    assert "（Asia/Shanghai）" in block
    assert block.startswith(f"{_ANCHOR_PREFIX}2026-12-24 星期四 21:30")


def test_render_time_block_format_regex_stability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """格式稳定性：正则全匹配（日期 YYYY-MM-DD / 中文星期 / HH:MM / 括号时区 + 固定声明句）。"""
    import re

    _use_timezone(monkeypatch, "Asia/Shanghai")
    block = render_time_block(lambda: datetime(2027, 1, 4, 0, 5))  # 2027-01-04 星期一

    pattern = re.compile(
        r"^【系统注入·当前时间】\d{4}-\d{2}-\d{2} 星期[一二三四五六日] "
        r"\d{2}:\d{2}（[A-Za-z0-9_+\-/]+）——"
        r'"今天/现在/最近/最新/下周一"等相对时间表达一律以该时间为基准推算，'
        r"不要凭训练记忆猜测当前日期。$"
    )
    assert pattern.match(block)
    assert "2027-01-04 星期一 00:05" in block  # 前导零补位


def test_render_time_block_default_clock_uses_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """缺省 now（不注入）：输出今天日期且格式合法（时钟真实路径冒烟）。"""
    _use_timezone(monkeypatch, "Asia/Shanghai")

    block = render_time_block()

    assert block.startswith(f"{_ANCHOR_PREFIX}{datetime.now().year:04d}-")
    assert block.endswith(_ANCHOR_TAIL)


def test_render_time_block_fallback_failure_reraises_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P3：时区回落自身亦失败（环境缺 tzdata）时抛回原异常，不暴露二次异常。"""
    import importlib

    tz_module = importlib.import_module("zoneinfo")

    class _FailingZoneInfo:
        def __init__(self, key: str) -> None:
            raise tz_module.ZoneInfoNotFoundError(f"no tzdata: {key}")

    monkeypatch.setattr(time_anchor, "ZoneInfo", _FailingZoneInfo)
    _use_timezone(monkeypatch, "Bad/Zone")

    with pytest.raises(tz_module.ZoneInfoNotFoundError, match="Bad/Zone"):
        render_time_block(lambda: datetime(2026, 12, 24, 21, 30))
