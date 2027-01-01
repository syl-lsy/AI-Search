"""preferences 域 DTO（api.md §9.1/§9.2——travel intake「提问后继续」开关，REQ-079/OQ-14）。

REST 键名 `ask_continue_enabled` 与存储键 `enabled`（pref_value 内层；pref_key=
`travel.intake.ask_continue`——db/models/preference.py PREF_KEY_ASK_CONTINUE）的
映射为**服务端固定转换**（钉定书 travel-b5-interface-sheet-20270101.md §四.4）：
本 DTO 只承载 REST 契约键面，PreferenceService 收发 bool（存储键形态在 service 内
转换）；设置页消费归批次 6（api.md §9 头注）。
"""
from pydantic import BaseModel, StrictBool


class AskContinueRead(BaseModel):
    """GET/PUT /api/v1/preferences/travel-intake 响应 data（api.md §9.1/§9.2）。

    GET 无行返回缺省 `{"ask_continue_enabled": false}` 不建行（api.md §9.1——读不
    写，沿 GET 无副作用惯例）；PUT 响应=写入后现值（形态同 §9.1）。"""

    ask_continue_enabled: bool


class AskContinueUpsert(BaseModel):
    """PUT /api/v1/preferences/travel-intake 请求体（api.md §9.2）。

    `ask_continue_enabled` 必填布尔——键缺失/非布尔（字符串/整数/null）一律
    400001（「非布尔 400001」逐字）：StrictBool 拒 lax 静默转换（`"true"`/`1`
    不收 true）——StrictBool 先例=ThreadPatchRequest.pinned（schemas/thread.py）。
    """

    ask_continue_enabled: StrictBool
