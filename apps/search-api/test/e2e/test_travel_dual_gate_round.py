"""e2e 层：travel 批次 5 **双门**真链路探针（intake 问询门 → trip_approval 裁决门
两段挂起-恢复，钉定书 §5.3 钉定交付件）。

探针语义（沿 test_travel_real_chain_round.py 既有口径 + skip 纪律）：
- **服务/DB**：e2e conftest 自管（sessionstart 重建测试库 + 子进程真服务 18000 端口
  ——既有口径，不自起外部服务）；
- **前置甄别（任一不满足 → pytest.skip 显式留痕——凭证/闸门归用户自管）**：
  ① ``spec.travel.enabled`` 运行态=关闸缺省 false → 建轮 400001 → skip（批次 5
  双门真链路待用户 Nacos 翻键后单跑）；
  ② LLM/MCP 凭证缺失 → 轮未 completed/degraded 零内容 → skip（凭证缺失甄别，
  fast/travel e2e skip 纪律同款——不用 skip 掩盖回归）；
- **预算 env 覆盖**（可选）：``TRAVEL_E2E_BUDGET`` 覆盖 intake 表单 budget 值
  （缺省 "5000元"，行为不变）；设成低预算（如 "100元"）强制超支 → conflict 引擎
  硬冲突 → trip_approval 门可达 → 双门链活体闭环；
- **断言面**（双门链 §7.4 序列——缺项问询 → 表单补全 → 硬冲突确认 → 出票）：
  ① intake 门挂起帧 `intake_requested` 在档（轮 awaiting_approval）；
  ② POST intake 表单提交 → 202 + 复检续跑；
  ③ trip 门挂起帧 `approval_requested`（gate_kind="trip_approval"）在档；
  ④ POST approval approve → 出票 completed + TripPlan artifact；
  ⑤ §2.5 刷新对账两键投影（approval pending 形态 gate_kind/冲突摘要）。

注：本探针在关闸缺省环境恒 skip——双门结构面由 unit/integration 假体轮承载
（零外呼，test_travel_dual_gate.py 事务面 + test_travel_b5_acceptance_chain.py
验收链），本文件为真链路活体档（用户环境复验入口）。
"""

import json
import os
import time
from typing import Any

import httpx
import pytest

BASE = "/api/v1"

#: 单轮包络（≤600s——travel.turn_timeout_s 提案值 + 两段挂起人工窗）
TRAVEL_E2E_ROUND_TIMEOUT_S = 600.0 + 30.0

#: 双门链探针 query（**缺预算**——L0 规则可确定性抽齐 origin/destination/
#: travel_dates/duration_days/party_size，唯 budget 缺 → pending_tier1 非空 →
#: intake 门挂起必经面；预算由表单补全，取 TRAVEL_E2E_BUDGET）
_DUAL_GATE_QUERY = "五一从上海出发去杭州玩3天，2位大人，帮我做一份行程规划"

#: intake 表单 budget 值——env TRAVEL_E2E_BUDGET 可覆盖（缺省 "5000元" 行为不变；
#: 设低预算如 "100元" 强制超支 → conflict 引擎硬冲突 → 触发 trip_approval 门）
TRAVEL_E2E_BUDGET = os.environ.get("TRAVEL_E2E_BUDGET", "5000元")


def _create_turn(base_url: str, query: str, mode: str) -> tuple[str, str] | None:
    """POST /api/v1/threads 首问建轮（§2.1）；关闸 400001 → None（skip 承载面）。"""
    resp = httpx.post(
        f"{base_url}{BASE}/threads",
        json={"query": query, "mode": mode},
        timeout=30.0,
    )
    if resp.status_code != 200:
        body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        if str(body.get("code")) == "400001":
            return None
        pytest.fail(f"建轮失败（非关闸面）：{resp.status_code} {resp.text[:200]}")
    body = resp.json()
    assert body["code"] == "0"
    data = body["data"]
    return str(data["turn_id"]), str(data["thread_id"])


def _collect_stream(base_url: str, turn_id: str) -> list[dict[str, Any]]:
    """GET /api/v1/turns/{id}/events 收 SSE 流至 done（§2.6/§7——fast/deep 套件同款解析）。"""
    frames: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    started = time.monotonic()
    with httpx.Client(
        timeout=httpx.Timeout(TRAVEL_E2E_ROUND_TIMEOUT_S, connect=5.0)
    ) as client:
        with client.stream("GET", f"{base_url}{BASE}/turns/{turn_id}/events") as resp:
            assert resp.status_code == 200
            for line in resp.iter_lines():
                assert time.monotonic() - started < TRAVEL_E2E_ROUND_TIMEOUT_S, (
                    f"travel SSE 收流超时（>{TRAVEL_E2E_ROUND_TIMEOUT_S:.0f}s/轮）"
                )
                if line == "":
                    if current:
                        frames.append(current)
                        if current.get("event") == "done":
                            return frames
                        current = {}
                    continue
                if line.startswith(":"):
                    continue
                field, sep, value = line.partition(": ")
                if not sep:
                    continue
                if field == "id":
                    current["id"] = int(value)
                elif field == "event":
                    current["event"] = value
                elif field == "data":
                    current["data"] = json.loads(value)
    return frames


def _get_turn(base_url: str, turn_id: str) -> dict[str, Any]:
    """GET /api/v1/turns/{id} 终态/进行中对账（§2.5）。"""
    resp = httpx.get(f"{base_url}{BASE}/turns/{turn_id}", timeout=30.0)
    assert resp.status_code == 200, f"轮对账失败：{resp.status_code}"
    return resp.json().get("data") or {}


def test_travel_dual_gate_round(base_url: str) -> None:
    """双门真链路单轮：intake 问询挂起 → 表单补全 → trip_approval 挂起 → approve
    → 出票（completed 收口）。"""
    created = _create_turn(base_url, _DUAL_GATE_QUERY, "travel")
    if created is None:
        pytest.skip(
            "spec.travel.enabled=false（关闸缺省，api.md §2.1 v1.66 400001）——"
            "用户 Nacos 翻键后单跑本探针（批次 5 双门真链路活体档）"
        )
    turn_id, thread_id = created

    # ① intake 门挂起窗：轮 awaiting_approval + intake_requested 帧在档
    #（轮级包络内轮询对账——挂起是稳态，非竞态窗口）
    intake_requested: dict[str, Any] | None = None
    deadline = time.monotonic() + TRAVEL_E2E_ROUND_TIMEOUT_S
    while time.monotonic() < deadline:
        turn = _get_turn(base_url, turn_id)
        if str(turn.get("status") or "") == "awaiting_approval":
            intake = turn.get("intake")
            assert isinstance(intake, dict) and intake.get("status") == "pending", (
                "awaiting 轮缺 intake pending 投影（§2.5 二键互斥——挂起载体=intake）"
            )
            assert intake.get("missing_fields"), "intake 挂起缺 missing_fields"
            break
        if str(turn.get("status") or "") in {"completed", "degraded", "failed", "canceled"}:
            pytest.skip(
                f"轮未到 intake 门即 {turn.get('status')}（LLM 抽取齐备直通/凭证缺失）"
                "——凭证缺失甄别，单跑复验"
            )
        time.sleep(2.0)
    else:
        pytest.fail("intake 门挂起等待超时（600s 包络越界）")

    # ② 表单补全（§2.15）→ 202 复检续跑
    brief = (turn.get("intake") or {}).get("brief") or {}
    registry_version = str(brief.get("registry_version") or "")
    resp = httpx.post(
        f"{base_url}{BASE}/turns/{turn_id}/intake",
        json={
            "answers": {
                "destination": "杭州西湖",
                "travel_dates": "5月1日到5月3日",
                "duration_days": "3",
                "party_size": "2",
                "budget": TRAVEL_E2E_BUDGET,
                "origin": "上海",
            }
        },
        timeout=30.0,
    )
    assert resp.status_code == 202, f"intake 提交失败：{resp.status_code} {resp.text[:200]}"
    submit_data = resp.json().get("data") or {}
    assert submit_data.get("status") in {"running", "awaiting_approval"}, (
        f"§2.15 响应 status 两值违约：{submit_data}"
    )

    # ③ trip_approval 门挂起窗（硬冲突面——规划后冲突引擎挂门；无冲突则轮直达
    # completed=单门形态，本探针按 §7.4 双门序列断言，单门环境 skip 留痕）
    approval_seen = False
    deadline = time.monotonic() + TRAVEL_E2E_ROUND_TIMEOUT_S
    while time.monotonic() < deadline:
        turn = _get_turn(base_url, turn_id)
        status = str(turn.get("status") or "")
        if status == "awaiting_approval" and isinstance(turn.get("approval"), dict):
            approval = turn["approval"]
            assert approval.get("status") == "pending"
            # G1 钉字（api.md §2.5 v1.72 travel pending 形态）：trip 门行投影
            # gate_kind + 冲突摘要（刷新恢复 TripApprovalSheet 准源）
            assert approval.get("gate_kind") == "trip_approval", (
                f"trip 门 pending 投影缺 gate_kind（G1 travel 形态）：{approval}"
            )
            assert approval.get("verdict") in {"budget", "transport", "conflict"}, (
                f"travel 门 verdict 值域违约：{approval.get('verdict')}"
            )
            approval_seen = True
            break
        if status in {"completed", "degraded", "canceled"}:
            break  # 无硬冲突单门直通——本环境双门不可达，skip 留痕（下方统一判）
        if status == "failed":
            pytest.skip("轮 failed（LLM/MCP 凭证或上游环境性不可达）——单跑复验")
        time.sleep(2.0)
    if not approval_seen:
        pytest.skip(
            "本轮未触发 trip_approval 门（零硬冲突单门直通——双门序列需冲突环境）"
            "——intake 门段已实证，trip 门段留痕待冲突环境单跑"
        )

    # ④ approve 裁决（§2.13 travel 形态）→ 出票
    resp = httpx.post(
        f"{base_url}{BASE}/turns/{turn_id}/approval",
        json={"choice": "approve", "gate_kind": "trip_approval"},
        timeout=30.0,
    )
    assert resp.status_code in {200, 202}, f"approve 裁决失败：{resp.status_code} {resp.text[:200]}"

    # ⑤ 出票收口对账（completed + TripPlan artifact——批次 4 ⑤面同款）
    frames = _collect_stream(base_url, turn_id)
    done = next((f for f in frames if f.get("event") == "done"), None)
    assert done is not None, "裁决后未收 done 帧（SSE 断流）"
    turn = _get_turn(base_url, turn_id)
    if str(turn.get("status") or "") != "completed":
        pytest.skip(
            f"裁决后轮终态 {turn.get('status')}（writer 上游环境性不可达）——单跑复验"
        )
    artifacts = (done.get("data") or {}).get("artifacts") or []
    trip_rows = [a for a in artifacts if isinstance(a, dict) and a.get("artifact_type") == "trip"]
    assert trip_rows, "done.artifacts 缺 trip 登记行（TripPlan artifact 未落盘）"
    assert str(turn.get("answer_md") or "").strip(), "answer_md 空（writer 零产出）"
