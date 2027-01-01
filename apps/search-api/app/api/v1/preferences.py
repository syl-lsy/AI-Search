"""preferences 域路由（api.md §9.1/§9.2——travel intake「提问后继续」开关，REQ-079/OQ-14）。

路由层零业务逻辑：无行回落缺省 false 不建行（§9.1 读不写）与 upsert 写入（§9.2）
均在 PreferenceService（T5-A 双门链路工单件，钉定书 §四.4 签名——本端点按签名调用
不实现）；REST 键名 ask_continue_enabled ↔ 存储键 enabled（pref_value 内层）的
固定转换在端点侧：本端点收发 REST 布尔键面、service 收发 bool。

**依赖缝延迟 import 钉注（集成缝——钉定书 §三.3 排期注记「B8 最小件建议先行或同
分支前置；集成缝联调在三源对齐时过全量门禁」）**：get_preference_service 函数体内
import PreferenceService——PreferenceService 文件归双门链路工单，函数体内 import
让本模块（含 app.main 挂载链）在两单交付时序任意下均可装载（缺省态两序皆安全同向）；
单测经 dependency_overrides 整体替换本缝（不触真 import），集成联调时真依赖解析。
"""
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_current_user, get_db
from app.schemas.preferences import AskContinueRead, AskContinueUpsert

router = APIRouter(prefix="/api/v1")


def get_preference_service(
    db: Annotated[AsyncSession, Depends(get_db)]
) -> Any:
    """偏好服务请求级实例（api 层统一依赖缝；单测经 dependency_overrides 替换）。

    get_db 用默认 request 作用域（get_feedback_service 同款理由：本端点无
    BackgroundTask、无跨提交读）；延迟 import 理由见模块 docstring 钉注。
    """
    from app.services.preference_service import PreferenceService  # noqa: PLC0415 —— 集成缝延迟 import（两单交付时序任意）

    return PreferenceService(db)


@router.get("/preferences/travel-intake", response_model=AskContinueRead)
async def read_travel_intake_preference(
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[Any, Depends(get_preference_service)],
) -> AskContinueRead:
    """「提问后继续」开关读取（api.md §9.1，§6 总表 #51）。

    无行返回缺省 `{"ask_continue_enabled": false}` **不建行**（读不写，沿 GET 无
    副作用惯例——行为在 service get_travel_intake_ask_continue）；语义：开启=
    intake sheet 挂起 `travel.intake.ask_continue_timeout_s`（缺省 300s）无作答
    自动收口 timeout_assist；关闭（缺省）=一直挂起直到作答。作用域仅 intake 问询
    门——trip_approval 裁决门不受本开关影响（裁决门禁静默放行红线）。
    """
    enabled = await service.get_travel_intake_ask_continue(user_id)
    return AskContinueRead(ask_continue_enabled=enabled)


@router.put("/preferences/travel-intake", response_model=AskContinueRead)
async def upsert_travel_intake_preference(
    payload: AskContinueUpsert,
    user_id: Annotated[str, Depends(get_current_user)],
    service: Annotated[Any, Depends(get_preference_service)],
) -> AskContinueRead:
    """upsert「提问后继续」开关（api.md §9.2，§6 总表 #52）。

    请求体必填布尔（非布尔/键缺失 → 400001——pydantic StrictBool 边界，零业务
    调用）；upsert 写 pref_key=`travel.intake.ask_continue`、pref_value=
    `{"enabled": <bool>}`（REST 键名↔存储键固定转换：端点收 REST 键面、service
    收 bool）；响应=写入后现值（形态同 §9.1 data）。
    """
    enabled = await service.upsert_travel_intake_ask_continue(
        user_id, payload.ask_continue_enabled
    )
    return AskContinueRead(ask_continue_enabled=enabled)
