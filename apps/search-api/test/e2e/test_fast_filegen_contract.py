"""e2e：fast 文件生成轮契约真链路（api.md §7.4 v1.63/64「快速模式文件生成形态」/
§2.5 v1.64 `artifacts`/`file_gen_intent`/followups 抑制行，REQ-075/076）。

**为什么单独起一个服务实例（L4 强制路径，端口 18002）**
沿 test_fast_followups.py 第二实例范式：共享 e2e 服务（:18000）的 Agent Spec 来自
运行态 Nacos L1，而本契约需要 `file_gen.fast_enabled=true ∧ shadow=false` 的种子面
（缺省双灰度关=G3 现状逐字节，nacos-config §3 v1.71/72）——运行态 Nacos 归用户运维
（单键热更、禁 FORCE），测试不得触达。因此以**显式环境覆盖**复现该路径并固化为用例
（不伪造节点、不 mock 图外钩子）：
- `NACOS_SERVER_ADDR=127.0.0.1:1`（不可达 → L1 拉取必然失败）+ `NACOS_STARTUP_TIMEOUT_S=1`
  + `NACOS_SNAPSHOT_DIR=<tmp>`（隔离磁盘快照 L3）+ `APP_ENV=dev`（L4 仅 dev 允许）；
- **spec 播种**：向 `NACOS_SNAPSHOT_DIR` 预写 spec dataId 文件（deepcopy
  `BUILTIN_DEFAULTS` spec + `file_gen.fast_enabled=True` + `shadow=False`，经启动
  路径磁盘快照预热通道校验后升 L3）。播种落点如实注记：真库无 spec 表（直连真库
  播种先例 `test_hitl_two_phase._seed` 播的是 threads/turns 业务行），分离进程服务
  的 spec 杠杆=L3 快照文件——本文件对**业务行/筛出面**仍直连真库（沿先例）；
  `SANDBOX_ENABLED=true` 显式翻开（前置四开关第一闸——.env.test 无该键=缺省 false，
  OS 环境变量高于 .env 文件故显式覆盖生效）。

服务仍走真 uvicorn + 真库（session 级 conftest 已重建并 upgrade head 的测试库）+
真 LLM（L4 model.mapping.light=qwen3.5-fast-ollama → LiteLLM → 本地 Ollama）+ 真
Nacos 提示词（L4 prompts，含批次 2 注册的 file_gen.script_writer/guide_* 四键）+
真沙箱（:8801 OpenSandbox）。

**压的契约面（结构断言，不比对文案）**
- ① 文件生成轮全链：意图落痕 `stage(rewrite,done).extra.file_gen_intent` 形如
  `{needs:true, kind, mode:"enforce"}` 在场 → `stage(file_gen,running/done)` 段位于
  正文（write done）之后、done 之前 → `done.artifacts[]` 条目恰五键
  `{artifact_id, artifact_type:"file_gen", filename, content_type, size_bytes}`
  （与 §2.5 `artifacts` 同形，size 为 int）→ **followups 零发射**（事件面/§2.5/
  turns 列三层——REQ-076 判定基于意图）；
- ② 反例轮（咨询题「什么是 PDF？」——契约 false 反例原文）：零 `stage(file_gen,*)`
  帧、done/§2.5 零 `artifacts` 键、rewrite done extra 零 `file_gen_intent` 键
  （G3 键可省——needs=false 零键）、followups 照常（非意图轮沿现状=A29 回归锚）；
- ③ 筛出面（REQ-076「可筛出」）：文件生成轮在 turn_events 留有可筛痕迹——stage 行
  按 JSONB 路径键 stage_key 可筛 file_gen 值、rewrite done 行 extra 可筛意图落痕键
  （SQL 按 turn_id 与事件类型过滤、取值全绑定参数；JSONB 字段判定在 Python 侧
  对取回 payload 评估——SQL 文本零字面量零 JSONB 算子，安全扫描红线）。

**skip 纪律（沿范式：只在「环境构造不出该路径」时挂牌；执行留批次 5 综合测试——
届时用户 dev 服务/镜像在线复跑）**
- 第二服务起不来 / 无 done 帧 / finish 非 completed → 环境性（LLM/检索侧不可用）；
- 轮 completed 且 rewrite 意图判定 needs=false（extra 零 `file_gen_intent` 键）→
  **模型判定面**环境性挂牌（明示请求漏判的质量问题归 A62 对照集标定线，非接线回归
  ——needs=false 零键是 G3 契约形态，接线面无从断言）；
- 轮 completed 且 file_gen 段 failed → **沙箱/镜像环境性**挂牌（skip 信息如实带出
  失败子因——SANDBOX_IMAGE=1.2 文档镜像 tag 翻键归用户动作，批次 5 复跑）；
- **硬失败不挂牌**（接线回归）：completed + 意图 needs=true 却零 file_gen 段
  （路由回归）/ file_gen done 而 done 无 artifacts（登记回归）/ followups 事件在场的
  意图轮（抑制回归）/ ②轮出现 file_gen 段或 artifacts（误触发面——G3 反例回归）。
"""

import copy
import json
import os
import signal
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import psycopg2
import pytest

from app.config_center.defaults import BUILTIN_DEFAULTS
from test.integration.test_sse import _assert_sse_envelope, _assert_stream_headers

ROOT = Path(__file__).resolve().parents[4]

#: 第二服务端口（:18000 共享 e2e / :18001 followups 范式实例——顺延取 :18002，
#: 避免同套件模块 fixture 潜在端口重叠）
L4_PORT = 18002
L4_BASE_URL = f"http://127.0.0.1:{L4_PORT}"

SPEC_DATA_ID = "ai_search.agent.spec.json"

#: 收流上限：单轮正文预算 120s（fast.turn_timeout_s）+ file_gen 轮包络延长 90s
#: （turn_extra_timeout_s，OQ-61）+ followups 生成 8s 与保活窗口余量
STREAM_TIMEOUT_S = 260.0

#: artifacts 条目契约五键（api.md §7.4 v1.63 / §2.5 v1.64）
ARTIFACT_BRIEF_KEYS = {
    "artifact_id",
    "artifact_type",
    "filename",
    "content_type",
    "size_bytes",
}

#: 题面①：契约正例形态（「给我一份 PDF 版/生成一个 XX 文件」判据族——明示生成/导出/
#: 制作文件请求）；题面②：契约 false 反例原文（咨询类——什么是 PDF）。
FILEGEN_QUERY = "帮我生成一份 PDF 版的项目周报模板文件"
CONSULT_QUERY = "什么是 PDF？"

#: turn_events payload 结构判定键（Python 侧评估——SQL 文本零字面量零 JSONB 算子）
_STAGE_EVENT_TYPE = "stage"
_STAGE_KEY_FIELD = "stage_key"
_FILEGEN_STAGE_KEY = "file_gen"
_REWRITE_STAGE_KEY = "rewrite"
_INTENT_EXTRA_FIELD = "extra"
_INTENT_FIELD = "file_gen_intent"


# ---- 第二服务生命周期（L4 强制路径 + spec L3 播种 + 沙箱总闸翻开） ----


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _stop(process: subprocess.Popen) -> None:
    """整组收尾（同 e2e/conftest.py 口径：SIGTERM → 收尸 → 组内残留 SIGKILL）。"""
    pgid = process.pid
    _signal_group(pgid, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    if _group_alive(pgid):
        _signal_group(pgid, signal.SIGKILL)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _seeded_spec() -> dict:
    """BUILTIN_DEFAULTS spec 深拷贝 + file_gen 双键翻 enforce 面（fast_enabled=true ∧
    shadow=false——route_after_synthesis 前两开关；rewrite 信号与沙箱闸为真链面）。"""
    spec = copy.deepcopy(BUILTIN_DEFAULTS[SPEC_DATA_ID])
    spec["file_gen"]["fast_enabled"] = True
    spec["file_gen"]["shadow"] = False
    return spec


@pytest.fixture(scope="module")
def l4_base_url(tmp_path_factory) -> Iterator[str]:
    """起 L4 强制路径服务（:18002）：Nacos 不可达 + 快照目录预播种 spec（L3 升级面）。"""
    snapshot_dir = tmp_path_factory.mktemp("nacos-filegen-snapshot")
    (snapshot_dir / SPEC_DATA_ID).write_text(
        json.dumps(_seeded_spec(), ensure_ascii=False), encoding="utf-8"
    )
    env = dict(os.environ)
    env["NACOS_SERVER_ADDR"] = "127.0.0.1:1"  # 必然连接失败 → L1 拉取失败
    env["NACOS_STARTUP_TIMEOUT_S"] = "1"  # 降级阶梯短预算（不拖慢测试）
    env["NACOS_SNAPSHOT_DIR"] = str(snapshot_dir)  # L3 播种+隔离（防读入存量快照）
    env["APP_ENV"] = "dev"  # L4 仅 dev 允许（production 503001 拒启动）
    env["SANDBOX_ENABLED"] = "true"  # 前置四开关第一闸（.env.test 缺省 false→翻开）
    env["LOG_FILE_DIR"] = "tmp/logs"

    process = subprocess.Popen(
        [
            "uv", "run", "--package", "search-api",
            "fastapi", "dev", "apps/search-api/app/main.py",
            "--port", str(L4_PORT),
            "--no-reload",
        ],
        cwd=ROOT,
        env=env,
        start_new_session=True,
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{L4_BASE_URL}/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if process.poll() is not None:  # 进程已退出：环境构造失败，直接挂牌
            _stop(process)
            pytest.skip(
                f"L4 强制路径服务启动失败（退出码 {process.returncode}）——"
                "环境构造不出该路径，filegen 契约 e2e 挂牌"
                "（执行留批次 5 综合测试，届时用户 dev 服务在线复跑）"
            )
        time.sleep(0.5)
    else:
        _stop(process)
        pytest.skip(
            "L4 强制路径服务 /health 未在 60s 内就绪——环境性，本文件挂牌"
            "（执行留批次 5 综合测试）"
        )

    try:
        yield L4_BASE_URL
    finally:
        _stop(process)


# ---- 链路辅助（沿 test_fast_followups.py 同构，本文件自足不跨测试模块 import）----


def _create_turn(base_url: str, query: str) -> str:
    """POST /api/v1/threads 建线程并启动 fast 轮（§2.1）。"""
    resp = httpx.post(
        f"{base_url}/api/v1/threads",
        json={"query": query, "mode": "fast"},
        timeout=30.0,
    )
    assert resp.status_code == 200, f"建轮失败：{resp.status_code} {resp.text}"
    data = resp.json()["data"]
    assert data["turn_id"] and data["thread_id"]
    return data["turn_id"]


def _collect_until_close(base_url: str, turn_id: str) -> list[dict]:
    """收 SSE 流至流关闭（file_gen 段在正文后、followups 在 done 后——必须读到收口）。"""
    frames: list[dict] = []
    current: dict = {}
    started = time.monotonic()
    with httpx.Client(timeout=httpx.Timeout(STREAM_TIMEOUT_S, connect=5.0)) as client:
        with client.stream("GET", f"{base_url}/api/v1/turns/{turn_id}/events") as resp:
            _assert_stream_headers(resp)
            for line in resp.iter_lines():
                assert time.monotonic() - started < STREAM_TIMEOUT_S, (
                    f"SSE 收流超时（>{STREAM_TIMEOUT_S:.0f}s）"
                )
                if line == "":
                    if current:
                        frames.append(current)
                        current = {}
                    continue
                if line.startswith(":"):
                    continue  # 心跳 ": ping" 与注释行不占 seq（§7.1）
                field, sep, value = line.partition(": ")
                assert sep, f"SSE 行形态违规（非 field: value）：{line!r}"
                if field == "id":
                    current["id"] = int(value)
                elif field == "event":
                    current["event"] = value
                elif field == "data":
                    current["data"] = json.loads(value)
    return frames


def _get_detail(base_url: str, turn_id: str) -> dict:
    resp = httpx.get(f"{base_url}/api/v1/turns/{turn_id}", timeout=30.0)
    assert resp.status_code == 200, f"终态对账失败：{resp.status_code} {resp.text}"
    body = resp.json()
    assert body["code"] == "0"
    return body["data"]


def _db_face(turn_id: str) -> tuple[object, int, bool]:
    """真库三面（直连；SQL 仅按轮与事件类型过滤、取值全绑定参数，payload 结构判定
    在 Python 侧评估——SQL 文本零字面量零 JSONB 算子，防注入扫描红线）：
    (turns.followups, file_gen 段行数, rewrite done 行 extra 是否携带意图落痕键)。"""
    conn = psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ["DB_PORT"]),
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        dbname=os.environ["DB_NAME"],
        connect_timeout=5,
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT followups FROM turns WHERE id = %s",
                (turn_id,),
            )
            row = cursor.fetchone()
            assert row is not None, "轮行不存在——建轮链路未落库"
            cursor.execute(
                "SELECT event_type, payload FROM turn_events WHERE turn_id = %s",
                (turn_id,),
            )
            rows = cursor.fetchall()
    finally:
        conn.close()
    filegen_rows = sum(
        1
        for event_type, payload in rows
        if event_type == _STAGE_EVENT_TYPE
        and isinstance(payload, dict)
        and payload.get(_STAGE_KEY_FIELD) == _FILEGEN_STAGE_KEY
    )
    has_intent_row = any(
        event_type == _STAGE_EVENT_TYPE
        and isinstance(payload, dict)
        and payload.get(_STAGE_KEY_FIELD) == _REWRITE_STAGE_KEY
        and _INTENT_FIELD in (payload.get(_INTENT_EXTRA_FIELD) or {})
        for event_type, payload in rows
    )
    return row[0], filegen_rows, has_intent_row


def _rewrite_done_extra(frames: list[dict]) -> dict:
    """stage(rewrite,done) 帧的 extra（恰一段——单轮单 rewrite；纠错回边不在本题面）。"""
    done = [
        f
        for f in frames
        if f["event"] == "stage"
        and f["data"].get("stage_key") == "rewrite"
        and f["data"].get("status") == "done"
    ]
    assert len(done) == 1, f"stage(rewrite,done) 应恰一段，实测 {len(done)}"
    return done[0]["data"].get("extra") or {}


def _filegen_stages(frames: list[dict]) -> list[dict]:
    return [
        f
        for f in frames
        if f["event"] == "stage" and f["data"].get("stage_key") == "file_gen"
    ]


def _run_round(
    base_url: str, query: str
) -> tuple[str, list[dict], dict, dict]:
    """跑一轮并返回 (turn_id, frames, detail, done 帧)；环境性失败挂牌（见模块
    docstring skip 纪律——只对「环境构造不出该路径」的形态 skip）。"""
    turn_id = _create_turn(base_url, query)
    frames = _collect_until_close(base_url, turn_id)
    detail = _get_detail(base_url, turn_id)

    assert frames, "事件流为空——建轮/收流链路未跑通"
    for frame in frames:
        _assert_sse_envelope(frame, turn_id)

    done_frames = [f for f in frames if f["event"] == "done"]
    if not done_frames:
        pytest.skip(
            "本轮无 done 帧（流提前关闭，failed 终态经 2.5 对账）——"
            f"环境性（LLM/检索不可用），detail.status={detail['status']}；"
            "执行留批次 5 综合测试（用户 dev 服务在线复跑）"
        )
    done = done_frames[0]
    if done["data"]["finish"] != "completed":
        pytest.skip(
            f"轮未 completed（finish={done['data']['finish']}）——LLM/检索侧环境性；"
            "执行留批次 5 综合测试"
        )
    return turn_id, frames, detail, done


# ---- 用例①：文件生成轮全链 ----


def test_e2e_fast_filegen_full_chain(l4_base_url):
    """明示文件生成请求 → 全链：意图落痕 → file_gen 段（正文后、done 前）→
    done.artifacts 五键 → followups 零发射（事件/§2.5/turns 三层）。

    环境性 skip：模型判定 needs=false（漏判归 A62 标定线）/ file_gen 段 failed
    （沙箱/镜像环境——skip 信息带失败子因）。硬失败不挂牌：意图在场却零 file_gen
    段（路由回归）/ file_gen done 而 done 无 artifacts（登记回归）/ followups 在场
    （抑制回归）。"""
    turn_id, frames, detail, done = _run_round(l4_base_url, FILEGEN_QUERY)

    # ①意图落痕（stage(rewrite,done).extra，api.md §2.5/§7.4）
    extra = _rewrite_done_extra(frames)
    intent = extra.get(_INTENT_FIELD)
    if intent is None or intent.get("needs") is not True:
        pytest.skip(
            "模型把明示文件生成请求判为 needs=false（extra 零意图落痕键=G3 契约形态，"
            "接线面无从断言）——**模型判定面**环境性（明示请求漏判归 A62 对照集标定线），"
            "执行留批次 5 综合测试复跑"
        )
    assert intent["mode"] == "enforce", (
        f"播种 shadow=false 的种子面下 mode 应为 enforce，实测 {intent['mode']}"
    )
    assert intent["kind"] is None or isinstance(intent["kind"], str), (
        f"kind 应为开放字符串或 null（OQ-74），实测 {intent['kind']!r}"
    )

    # ②file_gen 段在场且位于正文之后、done 之前（§7.4 插入位钉死形态）
    filegen = _filegen_stages(frames)
    assert filegen, (
        "意图 needs=true 却零 stage(file_gen,*) 帧——路由回归（硬失败不挂牌）"
    )
    write_done = [
        f
        for f in frames
        if f["event"] == "stage"
        and f["data"].get("stage_key") == "write"
        and f["data"].get("status") == "done"
    ]
    assert write_done, "缺 stage(write,done)——正文段时间线不完整"
    assert write_done[0]["id"] < filegen[0]["id"] < done["id"], (
        "file_gen 段应位于正文（write done）之后、done 之前（§7.4 插入位）"
    )
    statuses = [f["data"]["status"] for f in filegen]
    if "failed" in statuses:
        # REST errors[] 为白名单聚合形态（code/stage/count——诊断码面）；七值子因
        # slug 只在服务端日志（AgentLog warning），skip 信息如实带出可得面
        failure_diag = [
            item
            for item in (detail.get("errors") or [])
            if isinstance(item, dict) and item.get("code") == "file_gen_failed"
        ]
        pytest.skip(
            "file_gen 段 failed——**沙箱/镜像环境性**（诊断聚合如实带出："
            f"{failure_diag or statuses}；七值子因归服务端日志；SANDBOX_IMAGE=1.2 "
            "文档镜像 tag 翻键归用户动作），执行留批次 5 综合测试复跑"
        )
    assert statuses == ["running", "done"], (
        f"file_gen 段应为 running→done 两帧，实测 {statuses}"
    )

    # ③done.artifacts 五键（SSE 面 + §2.5 REST 面同形；size 归一 int）
    briefs = done["data"].get("artifacts")
    assert isinstance(briefs, list) and briefs, (
        "file_gen done 而 done 零 artifacts 键——登记回归（硬失败不挂牌；"
        "契约「仅文件生成轮成功时有」）"
    )
    for brief in briefs:
        assert set(brief) == ARTIFACT_BRIEF_KEYS, (
            f"artifacts 条目应恰五键 {sorted(ARTIFACT_BRIEF_KEYS)}，实测 {sorted(brief)}"
        )
        assert brief["artifact_type"] == "file_gen"
        assert isinstance(brief["size_bytes"], int) and brief["size_bytes"] > 0
        assert isinstance(brief["filename"], str) and brief["filename"]
        assert isinstance(brief["content_type"], str) and brief["content_type"]
    assert detail.get("artifacts") == briefs, (
        "§2.5 artifacts 与 done 帧不同形（自 turn_events done 帧重建面）"
    )

    # ④followups 零发射（REQ-076 判定基于意图——三层：事件面/§2.5/turns 列）
    assert not [f for f in frames if f["event"] == "followups"], (
        "文件生成意图轮出现 followups 事件——抑制回归（硬失败不挂牌）"
    )
    assert detail["followups"] is None, "§2.5 followups 应恒 null（意图轮不生成）"
    db_followups, filegen_rows, has_intent_row = _db_face(turn_id)
    assert db_followups is None, "turns.followups 应恒 null（意图轮不落库）"

    # ⑤筛出面（REQ-076「可筛出」）：file_gen 段行在场 + 意图落痕行在场
    assert filegen_rows >= 2, (
        f"turn_events 应可筛出 file_gen 段 ≥2 行（running+done），实测 {filegen_rows}"
    )
    assert has_intent_row, "turn_events rewrite done 行应可筛出意图落痕键（可筛面）"


# ---- 用例②：反例轮（咨询题）零 file_gen 段现状逐字节 ----


def test_e2e_fast_filegen_negative_round_plain(l4_base_url):
    """咨询题（契约 false 反例原文「什么是 PDF？」）→ 零 file_gen 段、零 artifacts、
    零意图落痕键（G3 键可省）、followups 照常（非意图轮沿现状=A29 回归锚）。"""
    turn_id, frames, detail, done = _run_round(l4_base_url, CONSULT_QUERY)

    # 零 file_gen 段（误触发面——G3 反例回归硬失败）
    assert not _filegen_stages(frames), (
        "咨询题轮出现 stage(file_gen,*) 帧——rewrite 误触发（REQ-076 判定面/A62 "
        "零误触发硬门方向，接线面不挂牌不得静默）"
    )
    # 零 artifacts（SSE 面 + §2.5 面——「非文件轮省略键」）
    assert "artifacts" not in done["data"], "非文件轮 done 帧不应携带 artifacts 键"
    assert "artifacts" not in detail, "非文件轮 §2.5 不应携带 artifacts 键"
    # 零意图落痕键（needs=false 零键=G3——存量轮 turn_events 逐字节）
    assert _INTENT_FIELD not in _rewrite_done_extra(frames), (
        "needs=false 轮 rewrite done extra 不应携带意图落痕键（G3 键可省）"
    )
    # 筛出反向：零 file_gen 行、零意图落痕行
    _db_followups, filegen_rows, has_intent_row = _db_face(turn_id)
    assert filegen_rows == 0 and not has_intent_row, (
        "咨询题轮 turn_events 不应有 file_gen 段行/意图落痕行（现状逐字节）"
    )
    # 非意图轮沿现状：followups 照常（范式纪律——enabled=true 为确定性前提，
    # 静默无事件即钩子回归；done 后至多一次且为末事件）
    followers = [f for f in frames if f["event"] == "followups"]
    assert len(followers) == 1, (
        f"非意图 completed 轮 followups 应恰一次（A29 回归锚），实测 {len(followers)}"
    )
    assert followers[0]["id"] > done["id"] and frames[-1]["event"] == "followups"
    assert detail["followups"] == followers[0]["data"]["items"]
