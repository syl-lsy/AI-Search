"""e2e 层：travel 真链路探针（真 LLM 真 MCP 单轮 ≤600s 包络——批次 4 ask F）。

探针语义（沿 deep e2e 契约测试既有口径 + skip 纪律）：
- **服务/DB**：e2e conftest 自管（sessionstart 重建测试库 + 子进程真服务 18000 端口
  ——既有口径，不自起外部服务）；
- **前置甄别（任一不满足 → pytest.skip 显式留痕——凭证/闸门归用户自管）**：
  ① ``spec.travel.enabled`` 运行态=关闸缺省 false → 建轮 400001 → skip（批次 5
  trip_approval 挂门/用户 Nacos 翻键后单跑）；
  ② LLM/MCP 凭证缺失 → 轮未 completed/degraded 零内容 → skip（单跑复验甄别——
  fast e2e skip 纪律，不用 skip 掩盖回归）；
- **断言面**（ask F）：轮 completed + TripPlan artifact 落盘（done.artifacts
  ``artifact_type=trip``）+ markdown 表格答案 + stage(orchestrate).extra.subagents
  四域 + stage(conflict) 面出现过；单轮 ≤600s 包络（travel.turn_timeout_s 提案值
  + 收流超时同量级）。

注：本探针在关闸缺省环境恒 skip——批次 4 交付的结构面由 unit/integration 假体轮
承载（零外呼），本文件为真链路活体档（批次 5+ / 用户环境复验入口）。
"""

import json
import time
from typing import Any

import httpx
import pytest

from app.agent.tools.travel.guards import TRAVEL_ROLES

BASE = "/api/v1"

#: 单轮包络（≤600s——travel.turn_timeout_s 提案值；收流超时+收尾余量）
TRAVEL_E2E_ROUND_TIMEOUT_S = 600.0 + 30.0

#: 探针 query（L0 全命中形态——目的地/中文日期段/人数/预算齐备；真实 LLM/MCP 消费）
_TRAVEL_QUERY = "5月1日到5月3日从上海出发去杭州玩3天，2位大人，预算5000元，帮我做一份行程规划"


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
                    f"travel SSE 收流超时（>{TRAVEL_E2E_ROUND_TIMEOUT_S:.0f}s/轮——600s 包络越界）"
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


def test_travel_real_chain_round(base_url: str) -> None:
    """真链路单轮：intake → 统筹四域 → 冲突引擎 → writer 出票（completed 收口）。"""
    created = _create_turn(base_url, _TRAVEL_QUERY, "travel")
    if created is None:
        pytest.skip(
            "spec.travel.enabled=false（关闸缺省，api.md §2.1 v1.66 400001）——"
            "用户 Nacos 翻键后单跑本探针（批次 5 挂门前的真链路活体档）"
        )
    turn_id, _thread_id = created
    frames = _collect_stream(base_url, turn_id)
    done = next((f for f in frames if f.get("event") == "done"), None)
    assert done is not None, "轮未收 done 帧（SSE 断流）"

    # 凭证/上游甄别门（沿 fast e2e skip 纪律——不用 skip 掩盖回归，单跑复验）
    turn = _get_turn(base_url, turn_id)
    status = str(turn.get("status") or "")
    if status != "completed":
        pytest.skip(
            f"轮终态 {status}（LLM/MCP 凭证或上游环境性不可达）——凭证缺失甄别，单跑复验"
        )

    # ① stage(orchestrate) subagents 四域（ask F 断言面）
    orchestrate_running = [
        f for f in frames
        if f.get("event") == "stage"
        and isinstance(f.get("data"), dict)
        and f["data"].get("stage_key") == "orchestrate"
        and f["data"].get("status") == "running"
    ]
    assert orchestrate_running, "orchestrate running 帧缺席"
    subagents = orchestrate_running[0]["data"].get("extra", {}).get("subagents") or []
    assert [entry.get("subtopic") for entry in subagents] == list(TRAVEL_ROLES)

    # ② stage(conflict) 面出现过（ask F 断言面）
    conflict_frames = [
        f for f in frames
        if f.get("event") == "stage"
        and isinstance(f.get("data"), dict)
        and f["data"].get("stage_key") == "conflict"
    ]
    assert conflict_frames, "conflict 面缺席"

    # ③ markdown 表格答案（writer 出票面——表格管道行在档）
    answer = str(turn.get("answer_md") or "")
    assert answer.strip(), "answer_md 空（writer 零产出）"
    assert "|" in answer, "答案无表格行（writer 表格纪律）"

    # ④ TripPlan artifact 落盘（done.artifacts artifact_type=trip——§八③面）
    done_data = done.get("data") or {}
    artifacts = done_data.get("artifacts") or []
    trip_rows = [a for a in artifacts if isinstance(a, dict) and a.get("artifact_type") == "trip"]
    assert trip_rows, "done.artifacts 缺 trip 登记行（TripPlan artifact 未落盘）"
    assert trip_rows[0].get("filename"), "trip 登记行缺 filename"

    # ⑤ travel 轮零 sources/images 帧（api.md §7.4 :1444 结构性抑制）
    assert all(
        f.get("event") not in {"sources", "images"} for f in frames
    ), "travel 轮出现 sources/images 帧（结构性抑制被破坏）"
