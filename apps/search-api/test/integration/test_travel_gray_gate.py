"""integration 层：travel 灰度总闸 API 面（api.md §2.1 v1.66——关闸期 mode=travel 一律 400001）。

真服务真库口径：真 ThreadService（gate 在 service 入口、先于任何写库）+ 资产中心内置
默认快照（spec.travel.enabled=false 缺省=G3 现状）。断言面：
- POST /threads（§2.1）mode=travel → 400 信封 {"code":"400001"}；
- POST /threads/{id}/turns（§2.4）mode=travel → 400 信封 {"code":"400001"}；
- mode=fast 同请求体零行为变化（G3 对照臂）。
"""

import uuid
from typing import Any

import pytest

from app.core.config import common_settings

pytestmark = pytest.mark.requires_db

_USER_ID = common_settings.default_user_id


@pytest.mark.usefixtures("b2_runtime")
class TestTravelGrayGateApi:
    async def test_create_thread_travel_mode_rejected_400001(
        self, async_client: Any, migrated_db: Any
    ) -> None:
        response = await async_client.post(
            "/api/v1/threads",
            json={"query": "帮我规划五一杭州三日游", "mode": "travel"},
            headers={"X-User-Id": _USER_ID},
        )
        assert response.status_code == 400
        assert response.json()["code"] == "400001"

    async def test_create_turn_travel_mode_rejected_400001(
        self, async_client: Any, migrated_db: Any
    ) -> None:
        response = await async_client.post(
            f"/api/v1/threads/{uuid.uuid4()}/turns",
            json={"query": "帮我规划五一杭州三日游", "mode": "travel"},
            headers={"X-User-Id": _USER_ID},
        )
        assert response.status_code == 400
        assert response.json()["code"] == "400001"

    async def test_fast_mode_unchanged_control_arm(
        self, async_client: Any, migrated_db: Any
    ) -> None:
        """G3 对照臂：fast 建轮走正常链路（非 400001——模型解析/建轮行为现状）。"""
        response = await async_client.post(
            "/api/v1/threads",
            json={"query": "LangGraph 是什么？", "mode": "fast"},
            headers={"X-User-Id": _USER_ID},
        )
        assert response.status_code == 200
        assert response.json()["code"] == "0"
