"""webhook 域异常（D3/s4 实装——langfuse-webhooks.md v1.0 §4 错误码）。

- 401001：webhook 签名校验失败——**四败因同码收敛**（头缺失/签名不匹配/超时间窗/
  密钥未配置），不泄露具体败因与配置状态（langfuse-webhooks.md §1 失败语义钉字）；
- 409009：experiments 端点同 benchmark+dataset 不同 config 的评测已在跑。
"""

from app.exception.base import BusinessException


class WebhookUnauthorizedException(BusinessException):
    """webhook 签名校验失败（401001）：四败因同码收敛不泄露败因。"""


class BenchmarkRunConflictException(BusinessException):
    """评测运行冲突（409009）：同 benchmark+dataset 不同 config 的评测已在跑。"""
