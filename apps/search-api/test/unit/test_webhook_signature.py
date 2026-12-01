"""unit 层：Langfuse webhook 签名校验表驱动测试（langfuse-webhooks.md v1.0 / D3，零网络）。

契约形状（docs/contract/langfuse-webhooks.md v1.0 §签名）：
- 头名 `x-langfuse-signature`，格式 `t=<unix秒>,v1=<hex>`；
- 签名消息 = `f"{t}.{raw_body}"` 的 HMAC-SHA256（secret 为密钥）；
- 比较用 `hmac.compare_digest`（常量时间）；时间窗 ±max_skew_s（缺省 300s，含边界）
  防重放；
- secret 为空（未配置）= 拒绝；
- 四败因（头缺失 / 签名不匹配 / 超时间窗 / 密钥未配置）在端点层收敛同码 401001
  不泄露败因——工具层只回布尔（本文件锁布尔语义）。

时间边界用 monkeypatch 冻结 time.time（真实时钟下 ±300 贴边用例有微秒级 flaky）。
"""

import hashlib
import hmac

import pytest

from app.utils.webhook_signature import (
    WEBHOOK_SIGNATURE_HEADER,
    verify_webhook_signature,
)

SECRET = "whsec_test_secret"
BODY = b'{"event":"experiment.started","run_id":"r-1"}'
FROZEN_NOW = 1_000_000.0


def _sign(t: int, body: bytes = BODY, secret: str = SECRET) -> str:
    """按契约格式构造合法签名头（测试侧独立实现，锁互实现漂移）。"""
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256)
    return f"t={t},v1={mac.hexdigest()}"


def _frozen_time(monkeypatch):
    monkeypatch.setattr("time.time", lambda: FROZEN_NOW)


@pytest.mark.parametrize(
    ("offset_s", "expected"),
    [
        (0, True),  # 当下
        (-30, True),  # 窗内（真实时钟安全内点）
        (30, True),  # 窗内（时钟偏移容忍）
        (-301, False),  # 超窗（重放）
        (301, False),  # 超窗（未来时间戳）
    ],
)
def test_time_window_table(monkeypatch, offset_s: int, expected: bool):
    _frozen_time(monkeypatch)
    header = _sign(int(FROZEN_NOW) + offset_s)
    assert verify_webhook_signature(BODY, header, SECRET) is expected


@pytest.mark.parametrize(
    ("offset_s", "expected"),
    [
        (-300, True),  # 下边界恰 300s=窗内（含边界语义）
        (300, True),  # 上边界恰 300s=窗内
        (-301, False),
        (301, False),
    ],
)
def test_time_window_exact_boundary(monkeypatch, offset_s: int, expected: bool):
    _frozen_time(monkeypatch)
    header = _sign(int(FROZEN_NOW) + offset_s)
    assert verify_webhook_signature(BODY, header, SECRET) is expected


def test_valid_signature_passes(monkeypatch):
    _frozen_time(monkeypatch)
    assert verify_webhook_signature(BODY, _sign(1_000_000), SECRET) is True


def test_tampered_body_rejected(monkeypatch):
    _frozen_time(monkeypatch)
    header = _sign(1_000_000)
    assert verify_webhook_signature(BODY + b"{}", header, SECRET) is False


@pytest.mark.parametrize(
    ("header", "case"),
    [
        (None, "头缺失"),
        ("", "空串头"),
        ("v1=deadbeef", "缺 t 段"),
        ("t=1760000000", "缺 v1 段"),
        ("t=1760000000,v1=", "空签名"),
        ("t=notanumber,v1=deadbeef", "t 非数字"),
        ("t=1760000000,v1=zzzz", "v1 非 hex"),
        ("t=1760000000,v1=DEADBEEF", "v1 大写 hex"),
        ("garbage", "任意畸形串"),
        ("t=1760000000,extra=1,v1=deadbeef", "多余段"),
        ("v1=deadbeef,t=1760000000", "段序颠倒"),
    ],
)
def test_malformed_headers_rejected(header, case):
    assert verify_webhook_signature(BODY, header, SECRET) is False, case


def test_wrong_secret_signature_rejected(monkeypatch):
    _frozen_time(monkeypatch)
    header = _sign(1_000_000, secret="whsec_other")
    assert verify_webhook_signature(BODY, header, SECRET) is False


def test_empty_secret_rejected():
    """密钥未配置（空串）= 拒绝——先于时间窗与签名比较（与真实时钟无关）。"""
    header = _sign(1_000_000, secret="")
    assert verify_webhook_signature(BODY, header, "") is False


def test_max_skew_override(monkeypatch):
    _frozen_time(monkeypatch)
    header = _sign(int(FROZEN_NOW) - 50)
    assert verify_webhook_signature(BODY, header, SECRET, max_skew_s=10) is False
    assert verify_webhook_signature(BODY, header, SECRET, max_skew_s=60) is True


def test_header_name_constant():
    assert WEBHOOK_SIGNATURE_HEADER == "x-langfuse-signature"


def test_compare_is_constant_time(monkeypatch):
    """常量时间比较代理断言：签名比较必须路由经 hmac.compare_digest（非 ==）。"""
    _frozen_time(monkeypatch)
    calls: list[tuple[str, str]] = []
    real = hmac.compare_digest

    def spy(a, b):
        calls.append((str(a)[:16], str(b)[:16]))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    assert verify_webhook_signature(BODY, _sign(1_000_000), SECRET) is True
    assert len(calls) == 1, "签名比较应恰经一次 hmac.compare_digest"
