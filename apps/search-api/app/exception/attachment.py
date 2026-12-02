"""附图域异常（api.md §0 错误码表 v1.49 两码：413002 / 415002，REQ-025 M4 批次 3）。

契约锚点（api.md :47/:49 逐字）：
- 413002 | 413 | 附图超过大小上限 | 附图提问（REQ-025）：单张图片解码后 > 5MB
  【v1.49 增——413001 已被 KB 上传占用顺延】；
- 415002 | 415 | 不支持的附图类型 | 附图提问（REQ-025）：data URL MIME 前缀不在
  {image/png, image/jpeg, image/webp, image/gif} 或与解码魔数不一致
  【v1.49 增——415001 已被 KB 上传占用顺延】。

非法 data URL（解码失败/非字符串/超 3 张）走既有 400001 校验码（BadRequestException
/ RequestValidationError），不复用本域异常（api.md §2.1 v1.49 定界）。

message 纪律：面向用户、零图片内容回显、零 data URL 片段回显（detail 带定位不回显
payload——B15 告警纪律同源）。
"""
from app.exception.base import BusinessException


class AttachmentTooLargeException(BusinessException):
    """附图超过大小上限（413002）：单张图片解码后 > 5MB（预检与解码后双闸）。"""


class AttachmentUnsupportedTypeException(BusinessException):
    """不支持的附图类型（415002）：MIME 前缀越界或前缀与解码魔数不一致。"""
