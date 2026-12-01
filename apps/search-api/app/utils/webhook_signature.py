"""Langfuse webhook 签名校验（langfuse-webhooks.md v1.0 / 规格 D3 定案形状）。

契约形状：
- 头名 `x-langfuse-signature`，格式 `t=<unix秒>,v1=<hex>`；
- 签名消息 = `f"{t}.{raw_body}"` 的 HMAC-SHA256（secret 为密钥）；
- 比较用 `hmac.compare_digest`（常量时间）；时间窗 ±max_skew_s（缺省 300s，
  **含边界**）防重放；
- secret 为空（未配置）= 拒绝；
- 四败因（头缺失 / 签名不匹配 / 超时间窗 / 密钥未配置）在端点层（s4 实装）收敛
  同码 401001 不泄露败因——本工具只回布尔（不泄露具体败因与配置状态）；
- **先验签、后解析 JSON**：调用方（s4 端点）必须先经本工具验签再碰请求体解析，
  顺序约束为契约钉字，本工具不解析 payload。

头解析为严格形态：恰两段、段序 t=→v1=、t 全数字、v1 小写 hex charset——任一
不满足一律 None→False（畸形头与大写 hex 同拒，不归一化大小写）。
"""

import hashlib
import hmac
import time

WEBHOOK_SIGNATURE_HEADER = "x-langfuse-signature"

_HEX_DIGITS = frozenset("0123456789abcdef")


def _parse_signature_header(header: str) -> tuple[int, str] | None:
    """`t=<unix秒>,v1=<hex>` 严格解析（段数/段序/charset 全校验，畸形一律 None）。"""
    parts = header.split(",")
    if len(parts) != 2:
        return None
    t_part, v1_part = parts
    if not t_part.startswith("t=") or not v1_part.startswith("v1="):
        return None
    t_raw = t_part[2:]
    v1_raw = v1_part[3:]
    if not t_raw.isdigit():
        return None
    if not v1_raw or not set(v1_raw) <= _HEX_DIGITS:
        return None
    return int(t_raw), v1_raw


def verify_webhook_signature(
    raw_body: bytes,
    header: str | None,
    secret: str,
    *,
    max_skew_s: int = 300,
) -> bool:
    """验证 Langfuse webhook 签名（四败因统一 False，不泄露败因与配置状态）。"""
    if not secret:
        return False  # 密钥未配置（空串）= 拒绝（先于时间窗与签名比较）
    if not header:
        return False  # 头缺失（None/空串）
    parsed = _parse_signature_header(header)
    if parsed is None:
        return False  # 头形态畸形
    t, v1 = parsed
    if abs(int(time.time()) - t) > max_skew_s:
        return False  # 超时间窗（重放/时钟偏移超限）
    expected = hmac.new(
        secret.encode(), f"{t}.".encode() + raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(v1, expected)
