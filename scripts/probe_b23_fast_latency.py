"""B23/REQ-070 fast 思考档翻 low 的双臂对照性能探针（A 臂=off 基线 / B 臂=low）。

背景：B23 工单拟把 `fast.thinking` 种子翻到 low（运行态 Nacos 仍为 off，用户单键翻
`off→low`）。翻键前先用本脚本记录**当前 off 档**基线（A 臂），翻键后以**同一脚本、
同一题面、同一顺序**复跑 low 档（B 臂），两臂逐项对照即可把性能变化干净归因到思考档
（同机同题同序，排除了 M4 历史基线「环境与题面不同、参照不对照」的干扰）。

判定口径（docs/contract/api.md §5.1 v1.22）：**P50 ≤ 30s 且 P90 ≤ 60s**，锚点 =
提交（POST turns 发出）→ 正文首字（首个 `event: token` 帧到达）。正文生成时长不计入。
这是与用户真实体感一致的口径——探针按前端时序实现：先 POST 建轮拿到 turn_id，
随即订阅 SSE（EventBus 对非终态轮保留重放缓冲，订阅晚到的帧会补齐，不丢首字）。

B 臂的关键附加证据 = **思考流可见性**：统计每轮首个 `thinking` 帧时刻与 delta 帧数、
所属 stage_key。off 档若出现 delta>0 的轮（GLM 回退腿微量思考流）如实记录但不影响
基线判定（A 臂判定只看正文首字延迟）；low 档预期思考流显著上行——这是 low 档是否
真正生效的运行态证据。

行为面：
  1. POST /api/v1/threads 建探针专用 thread（warmup 轮不计入统计）；
  2. PATCH /api/v1/threads/{id} 把 title 标为 `B23-R45 双臂对照 <臂> 档 <时间序>`；
  3. 串行 N 轮（默认 12）POST /api/v1/threads/{id}/turns（mode=fast，固定 12 题数组，
     轮序固定以便双臂逐轮对齐）+ 每轮订阅 `GET /api/v1/turns/{id}/events` 读至 done；
  4. 汇总 P50/P90/max/min + 门线判定 + 思考流可见轮数占比 + 终态分布。

安全（SSRF 守卫，显式形态）：所有请求统一经 `_open()` 发出口，该函数**解析 URL 后
校验 `scheme == "http"` 且 `netloc == "127.0.0.1:8300"`（host/port 再次逐项比对）
才发请求**，非本机目标直接抛 `SsrfGuardError`。重定向一律拒绝（自定义
HTTPRedirectHandler 对任何 3xx 抛错）——否则一个本机响应里的 Location 就能把请求
带出白名单。路径中的 turn/thread id 只允许 `[0-9a-zA-Z-]`（防路径注入）。

副作用：轮次会写入真实 dev 库（探针 thread 留档，**不清理**——用户可在自己的库/前端
看到这批轮次，便于复核首字延迟与思考链展示）。

运行（仓库根）：
    uv run python scripts/probe_b23_fast_latency.py 12
    uv run python scripts/probe_b23_fast_latency.py --help
退出码：0 = 跑完（无论门线 PASS/FAIL，门线判定在汇总节给出）；1 = 零有效轮或运行面失败。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any

#: 探针唯一目标（本机 dev 服务）。任何其他目标都会被 SSRF 守卫拒绝。
API_BASE = "http://127.0.0.1:8300"
_ALLOWED_SCHEME = "http"
_ALLOWED_NETLOC = "127.0.0.1:8300"
_ALLOWED_HOST = "127.0.0.1"
_ALLOWED_PORT = 8300

#: 门线（api.md §5.1 v1.22：P50 ≤ 30s、P90 ≤ 60s，锚点=提交→正文首字）
GATE_P50_S = 30.0
GATE_P90_S = 60.0

#: 建轮 POST 超时。契约「立即返回」，但实测 dev 单进程在上一轮收尾（followups/落库）
#: 期间偶发数秒~数十秒停顿——30s 会把「已受理但响应慢」误判为失败（A 臂首跑 6/12 轮
#: 即此形态：POST 超时后重试撞 409001，证明服务端其实已建轮）。放宽到 90s 并把 409
#: 当作「上一轮仍在跑」的退避信号重试，使统计样本不被环境停顿吞掉。
_POST_TIMEOUT_S = 90.0
#: 409 / 超时的重试间隔与次数（409 = 线程仍有 running 轮，等它收尾）
_RETRY_SLEEP_S = 3.0
_MAX_POST_ATTEMPTS = 12
#: 建轮前等线程 idle 的上限（隔离上一轮收尾残留，避免无谓 409）
_IDLE_WAIT_S = 90.0

#: 固定 12 题（轮序固定 → 双臂逐轮可对齐；覆盖技术对比/机制/协议/工程实践四类）
QUESTIONS: tuple[str, ...] = (
    "RAG 里的 RRF 融合是怎么工作的？",
    "SQLite 和 PostgreSQL 的主要区别是什么？",
    "LangGraph 的 Send API 用来做什么？",
    "HTTP 401 和 403 状态码有什么区别？",
    "数据库连接池的作用是什么？",
    "SSE 和 WebSocket 各有什么适用场景？",
    "HTTPS 证书验证的流程是怎样的？",
    "Docker 容器和虚拟机有什么区别？",
    "asyncio.gather 和 asyncio.wait 有什么区别？",
    "JWT 的签名是如何验证的？",
    "pgvector 的 HNSW 索引原理是什么？",
    "CDN 的基本原理是什么？",
)

#: 建线程用的 warmup 问题（该轮不计入统计，只用于把 thread 建出来）
_WARMUP_QUERY = "B23-R45 探针 warmup：用一句话说明什么是倒排索引。"


class SsrfGuardError(RuntimeError):
    """目标 URL 未通过本机白名单校验。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """拒绝一切重定向——防本机响应把请求带出 SSRF 白名单。"""

    def redirect_request(  # type: ignore[override]
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"redirect blocked by SSRF guard: {newurl}",
            headers,
            fp,
        )


_OPENER = urllib.request.build_opener(_NoRedirect)


def _guard_url(url: str) -> None:
    """SSRF 守卫：解析后校验 scheme + netloc/host/port 三元白名单。"""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != _ALLOWED_SCHEME:
        raise SsrfGuardError(f"scheme 非白名单: {parts.scheme!r}")
    if parts.netloc != _ALLOWED_NETLOC:
        raise SsrfGuardError(f"netloc 非白名单: {parts.netloc!r}")
    if parts.hostname != _ALLOWED_HOST:
        raise SsrfGuardError(f"host 非白名单: {parts.hostname!r}")
    try:
        port = parts.port
    except ValueError as exc:  # 非法端口字面量
        raise SsrfGuardError(f"端口非法: {exc}") from exc
    if port != _ALLOWED_PORT:
        raise SsrfGuardError(f"port 非白名单: {port!r}")


def _safe_id(value: str, *, what: str) -> str:
    """路径参数守卫：id 只允许 uuid 形态字符，杜绝路径/查询注入。"""
    text = str(value)
    if not text or not all(ch.isalnum() or ch == "-" for ch in text):
        raise ValueError(f"{what} 形态非法: {text!r}")
    return text


def _open(
    method: str, path: str, *, payload: dict[str, Any] | None = None, timeout: float
) -> Any:
    """唯一 HTTP 出口：守卫 → 请求 → 返回 response（调用方负责 close）。"""
    url = API_BASE + path
    _guard_url(url)  # 显式到「解析后校验才发请求」——不得省略
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    return _OPENER.open(request, timeout=timeout)


def _request_json(
    method: str, path: str, *, payload: dict[str, Any] | None = None, timeout: float = 30.0
) -> dict[str, Any]:
    """发请求并解 `{"code","message","data"}` 信封；非 code=0 抛 RuntimeError。"""
    with _open(method, path, payload=payload, timeout=timeout) as response:
        body = response.read().decode("utf-8", errors="replace")
    try:
        envelope = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{method} {path} 响应非 JSON: {body[:200]!r}") from exc
    if str(envelope.get("code")) != "0":
        raise RuntimeError(
            f"{method} {path} 失败: code={envelope.get('code')} "
            f"message={str(envelope.get('message'))[:200]}"
        )
    data = envelope.get("data")
    return data if isinstance(data, dict) else {}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _percentile(values: list[float], p: float) -> float | None:
    """线性插值分位数（numpy 默认口径），单样本原值返回。"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * p / 100.0
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def _parse_sse_frame(
    event_name: str | None, data_lines: list[str]
) -> tuple[str, dict[str, Any]] | None:
    """把一帧 (event, data[...]) 解成 (事件名, payload)；坏帧返回 None。"""
    if not data_lines:
        return None
    raw = "\n".join(data_lines)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    name = event_name or str(payload.get("type") or "")
    return name, payload


def _consume_turn(
    turn_id: str, t0: float, *, sse_timeout: float
) -> dict[str, Any]:
    """订阅一轮 SSE 读至 done，返回首字/思考流/终态指标（异常亦以指标返回）。

    t0 = 提交时刻（perf_counter）。所有时刻均相对 t0 计算——即用户视角的
    「提交 → 首字到达」延迟，与前端「POST 拿 turn_id 后订阅」时序同构。
    """
    deadline = t0 + sse_timeout
    first_token_s: float | None = None
    thinking_first_s: float | None = None
    thinking_stage_key: str | None = None
    thinking_deltas = 0
    thinking_aggregate_frames = 0
    finish: str | None = None
    degraded: bool | None = None
    degraded_reason: str | None = None
    source_count: int | None = None
    duration_ms: int | None = None
    event_count = 0
    error: str | None = None
    terminal = False
    wall_s: float | None = None

    sse_path = f"/api/v1/turns/{_safe_id(turn_id, what='turn_id')}/events"
    try:
        with _open("GET", sse_path, timeout=sse_timeout) as response:
            event_name: str | None = None
            data_lines: list[str] = []
            for raw_line in response:
                if time.perf_counter() > deadline:
                    error = f"SSE 读超时（{sse_timeout:.0f}s 内未见 done）"
                    break
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    frame = _parse_sse_frame(event_name, data_lines)
                    event_name, data_lines = None, []
                    if frame is None:
                        continue
                    name, payload = frame
                    event_count += 1
                    now_s = time.perf_counter() - t0
                    if name == "token":
                        if first_token_s is None and str(payload.get("delta") or ""):
                            first_token_s = now_s
                    elif name == "thinking":
                        if "delta" in payload:
                            thinking_deltas += 1
                            if thinking_first_s is None and str(payload.get("delta") or ""):
                                thinking_first_s = now_s
                                thinking_stage_key = payload.get("stage_key")
                        else:
                            thinking_aggregate_frames += 1
                            if thinking_first_s is None:
                                thinking_stage_key = payload.get("stage_key")
                    elif name == "done":
                        finish = payload.get("finish")
                        degraded = payload.get("degraded")
                        degraded_reason = payload.get("degraded_reason")
                        source_count = payload.get("source_count")
                        duration_ms = payload.get("duration_ms")
                        terminal = True
                        break
                    elif name == "error":
                        code = payload.get("code")
                        error = f"error 事件: code={code}"
                        terminal = True
                        break
                    continue
                if line.startswith(":"):
                    continue  # 心跳注释（不占 seq）
                if line.startswith("event:"):
                    event_name = line[len("event:") :].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[len("data:") :].lstrip())
                # id: 行（=seq）本探针不消费——全量重放起点由 Last-Event-ID 缺省语义保证
            if not terminal and error is None:
                error = "SSE 流关闭但未见 done（failed 轮对账口径：仅 error 后关闭）"
    except Exception as exc:  # noqa: BLE001 —— 单轮失败如实记录、不中断整批
        error = f"SSE 读失败: {type(exc).__name__}: {str(exc)[:240]}"
    wall_s = time.perf_counter() - t0

    return {
        "first_token_s": first_token_s,
        "thinking_first_s": thinking_first_s,
        "thinking_stage_key": thinking_stage_key,
        "thinking_deltas": thinking_deltas,
        "thinking_aggregate_frames": thinking_aggregate_frames,
        "finish": finish,
        "degraded": degraded,
        "degraded_reason": degraded_reason,
        "source_count": source_count,
        "duration_ms": duration_ms,
        "wall_s": wall_s,
        "event_count": event_count,
        "terminal": terminal,
        "error": error,
    }


def _wait_thread_idle(thread_id: str, *, max_wait: float = _IDLE_WAIT_S) -> bool:
    """建轮前等线程无 running/queued 轮（上一轮收尾残留隔离）。

    线程详情 GET 只读轮次骨架（§2.3，唯一副作用=未读转已读，探针 thread 零影响）。
    等不到也不阻断——交给建轮的重试路径兜底。
    """
    safe = _safe_id(thread_id, what="thread_id")
    deadline = time.perf_counter() + max_wait
    while time.perf_counter() < deadline:
        try:
            detail = _request_json("GET", f"/api/v1/threads/{safe}", timeout=30.0)
        except Exception as exc:  # noqa: BLE001 —— 读详情失败不阻断主流程
            print(f"[probe]   WARN 线程详情读取失败（忽略）: {type(exc).__name__}")
            time.sleep(_RETRY_SLEEP_S)
            continue
        turns = detail.get("turns") or []
        busy = [
            turn
            for turn in turns
            if isinstance(turn, dict)
            and turn.get("status")
            in ("running", "queued", "pending", "awaiting_approval")
        ]
        if not busy:
            return True
        time.sleep(2.0)
    print(f"[probe]   WARN 线程 idle 等待 {max_wait:.0f}s 超时（继续尝试建轮）")
    return False


def _create_turn(thread_id: str, query: str) -> tuple[str, Any, int, float]:
    """POST 建轮（带 409/超时退避重试），返回 (turn_id, status, 尝试次数, 成功提交时刻)。

    409001 = 该线程仍有 running 轮（并发策略缺省 reject）→ 等它收尾再试；
    超时 = 服务端可能已受理本请求（A 臂实证：超时后下一次尝试 409，证明轮已建）
    → 同样退避重试，此时会先撞 409 直到那条「幽灵轮」收尾。
    """
    safe_thread = _safe_id(thread_id, what="thread_id")
    last_error: Exception | None = None
    for attempt in range(1, _MAX_POST_ATTEMPTS + 1):
        t0 = time.perf_counter()
        try:
            created = _request_json(
                "POST",
                f"/api/v1/threads/{safe_thread}/turns",
                payload={"query": query, "mode": "fast"},
                timeout=_POST_TIMEOUT_S,
            )
        except urllib.error.HTTPError as exc:
            last_error = exc
            try:
                body = exc.read().decode("utf-8", errors="replace")[:160]
            except Exception:  # noqa: BLE001 —— 错误体读取失败不影响重试判定
                body = ""
            print(f"[probe]   POST 第{attempt}次 HTTP {exc.code} {body}")
            if exc.code != 409:
                raise
            time.sleep(_RETRY_SLEEP_S)
            continue
        except Exception as exc:  # noqa: BLE001 —— 超时/连接异常一律退避重试
            last_error = exc
            print(f"[probe]   POST 第{attempt}次 {type(exc).__name__}: {str(exc)[:160]}")
            time.sleep(_RETRY_SLEEP_S)
            continue
        turn_id = _safe_id(str(created.get("turn_id") or ""), what="turn_id")
        return turn_id, created.get("status"), attempt, t0
    raise RuntimeError(
        f"建轮重试耗尽（{_MAX_POST_ATTEMPTS} 次）: {type(last_error).__name__}: {last_error}"
    )


def _run_round(thread_id: str, query: str, *, sse_timeout: float) -> dict[str, Any]:
    """跑一轮追问：等 idle → POST turns（重试）→ 订阅 SSE 读至 done。"""
    submitted_at = _now_iso()
    _wait_thread_idle(thread_id)
    try:
        turn_id, status, attempts, t0 = _create_turn(thread_id, query)
    except Exception as exc:  # noqa: BLE001 —— 单轮失败如实记录、不中断整批
        return {
            "index": 0,
            "query": query,
            "submitted_at": submitted_at,
            "turn_id": "",
            "status": "-",
            "attempts": _MAX_POST_ATTEMPTS,
            **_empty_metrics(),
            "error": f"建轮失败: {type(exc).__name__}: {str(exc)[:240]}",
        }
    metrics = _consume_turn(turn_id, t0, sse_timeout=sse_timeout)
    return {
        "index": 0,  # 由调用方回填
        "query": query,
        "submitted_at": submitted_at,
        "turn_id": turn_id,
        "status": status,
        "attempts": attempts,
        **metrics,
    }


def _empty_metrics() -> dict[str, Any]:
    """失败轮的零值指标（键集与 _consume_turn 完全一致，便于汇总统计）。"""
    return {
        "first_token_s": None,
        "thinking_first_s": None,
        "thinking_stage_key": None,
        "thinking_deltas": 0,
        "thinking_aggregate_frames": 0,
        "finish": None,
        "degraded": None,
        "degraded_reason": None,
        "source_count": None,
        "duration_ms": None,
        "wall_s": None,
        "event_count": 0,
        "terminal": False,
        "error": None,
    }


def _wait_terminal(turn_id: str, *, sse_timeout: float) -> dict[str, Any]:
    """等待一个**已存在**的轮次到终态（warmup 用——建线程已自动启动该轮）。

    先等终态再发下一轮，否则同线程并发提问会按 on_conflict 缺省策略返回 409001。
    """
    t0 = time.perf_counter()
    return _consume_turn(turn_id, t0, sse_timeout=sse_timeout)


def _create_thread() -> tuple[str, str]:
    """建探针 thread（warmup 轮），返回 (thread_id, warmup_turn_id)。"""
    data = _request_json(
        "POST", "/api/v1/threads", payload={"query": _WARMUP_QUERY, "mode": "fast"}
    )
    thread_id = _safe_id(str(data.get("thread_id") or ""), what="thread_id")
    turn_id = _safe_id(str(data.get("turn_id") or ""), what="turn_id")
    return thread_id, turn_id


def _tag_thread_title(thread_id: str, label: str) -> None:
    """标注探针 thread 标题（用户可见的留档标记）。失败仅告警不中断。"""
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    title = f"B23-R45 双臂对照 {label} 档 {stamp}"
    try:
        _request_json("PATCH", f"/api/v1/threads/{thread_id}", payload={"title": title})
        print(f"[probe] thread 标题已标注: {title}")
    except Exception as exc:  # noqa: BLE001 —— 标注失败不影响探针主流程
        print(f"[probe] WARN thread 标题标注失败（不中断）: {type(exc).__name__}: {exc}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="B23/R45 fast 思考档双臂对照性能探针（A=off / B=low）"
    )
    parser.add_argument(
        "rounds", nargs="?", type=int, default=12, help="统计轮数（默认 12）"
    )
    parser.add_argument(
        "--sleep", type=float, default=2.0, help="轮间休眠秒数（默认 2.0）"
    )
    parser.add_argument(
        "--sse-timeout",
        type=float,
        default=150.0,
        help="单轮 SSE 读超时秒数（默认 150）",
    )
    parser.add_argument(
        "--label",
        default="A",
        help="臂标签（A=off 当前基线 / B=low 翻键后复跑），仅用于标题与汇总输出",
    )
    parser.add_argument(
        "--thinking-mode",
        default="off",
        help="运行态思考档标注（off / low），仅记录进汇总",
    )
    args = parser.parse_args(argv)

    if args.rounds <= 0:
        print("[probe] rounds 必须 > 0")
        return 2

    print(f"[probe] 目标={API_BASE}（SSRF 白名单：scheme=http ∧ netloc=127.0.0.1:8300）")
    print(
        f"[probe] 臂={args.label} 标注档={args.thinking_mode} "
        f"轮数={args.rounds} 轮间休眠={args.sleep}s SSE 超时={args.sse_timeout}s"
    )

    try:
        thread_id, warmup_turn_id = _create_thread()
    except Exception as exc:  # noqa: BLE001 —— 服务不可达/建线程失败直接退出
        print(f"[probe] FATAL 建探针 thread 失败: {type(exc).__name__}: {exc}")
        return 1
    print(f"[probe] thread={thread_id} warmup_turn={warmup_turn_id}")
    _tag_thread_title(thread_id, args.label)
    print("[probe] warmup 轮（不计入统计）等待终态…")
    warmup = _wait_terminal(warmup_turn_id, sse_timeout=args.sse_timeout)
    print(
        f"[probe] warmup 结果 finish={warmup.get('finish')} "
        f"error={warmup.get('error')}"
    )
    if not warmup.get("terminal"):
        print(
            "[probe] FATAL warmup 轮未达终态——后续轮会被并发策略拒绝（409001），中止。"
            f"（error={warmup.get('error')}）"
        )
        return 1
    if warmup.get("finish") is None:
        print(
            "[probe] NOTE warmup 轮以 error/failed 收束（非 completed）——thread 已可继续追问，"
            "如实记录不阻断。"
        )

    records: list[dict[str, Any]] = []
    for index in range(1, args.rounds + 1):
        query = QUESTIONS[(index - 1) % len(QUESTIONS)]
        print(f"\n[probe] ── round {index}/{args.rounds}: {query}")
        record = _run_round(thread_id, query, sse_timeout=args.sse_timeout)
        record["index"] = index
        records.append(record)
        first = record["first_token_s"]
        thinking = record["thinking_first_s"]
        print(
            f"[probe] round {index:02d} "
            f"first_token={'%.2fs' % first if first is not None else '-'} "
            f"thinking={('%.2fs' % thinking) if thinking is not None else '-'} "
            f"think_deltas={record['thinking_deltas']} "
            f"stage={record['thinking_stage_key'] or '-'} "
            f"finish={record['finish']} degraded={record['degraded']} "
            f"src={record['source_count']} wall={'%.1fs' % record['wall_s'] if record['wall_s'] else '-'}"
            + (f" retry={record['attempts']}" if record.get("attempts", 1) > 1 else "")
            + (f" error={record['error']}" if record["error"] else "")
        )
        if index < args.rounds:
            time.sleep(args.sleep)

    # ── 汇总 ───────────────────────────────────────────────────────────────
    latencies = [r["first_token_s"] for r in records if isinstance(r["first_token_s"], (int, float))]
    latencies_f = [float(v) for v in latencies]
    p50 = _percentile(latencies_f, 50)
    p90 = _percentile(latencies_f, 90)
    p_max = max(latencies_f) if latencies_f else None
    p_min = min(latencies_f) if latencies_f else None
    mean = sum(latencies_f) / len(latencies_f) if latencies_f else None

    gate_pass = (
        p50 is not None and p90 is not None and p50 <= GATE_P50_S and p90 <= GATE_P90_S
    )
    thinking_visible = [r for r in records if (r["thinking_deltas"] or 0) > 0]
    thinking_visible_ratio = (
        len(thinking_visible) / len(records) if records else 0.0
    )
    finish_counts: dict[str, int] = {}
    for record in records:
        key = str(record["finish"]) if record["finish"] else "none"
        finish_counts[key] = finish_counts.get(key, 0) + 1

    print("\n" + "=" * 78)
    print(f"[probe] 汇总 —— B23/R45 fast 延迟（臂={args.label} 档={args.thinking_mode}）")
    print(f"[probe] 统计轮数={len(records)} 有效首字样本={len(latencies_f)}")
    print(
        f"[probe] P50={'%.2fs' % p50 if p50 is not None else '-'} "
        f"P90={'%.2fs' % p90 if p90 is not None else '-'} "
        f"min={'%.2fs' % p_min if p_min is not None else '-'} "
        f"max={'%.2fs' % p_max if p_max is not None else '-'} "
        f"mean={'%.2fs' % mean if mean is not None else '-'}"
    )
    print(
        f"[probe] 门线（P50≤{GATE_P50_S:.0f}s ∧ P90≤{GATE_P90_S:.0f}s）-> "
        f"{'PASS' if gate_pass else 'FAIL'}"
        + ("" if gate_pass else "　→ 建议回退 fast.thinking=off 并复核")
    )
    print(
        f"[probe] 思考流可见轮数={len(thinking_visible)}/{len(records)} "
        f"（占比 {thinking_visible_ratio:.0%}；delta 帧总数="
        f"{sum((r['thinking_deltas'] or 0) for r in records)}；"
        f"聚合帧总数={sum((r['thinking_aggregate_frames'] or 0) for r in records)}）"
    )
    print(f"[probe] 终态分布={finish_counts}")

    summary = {
        "arm": args.label,
        "thinking_mode": args.thinking_mode,
        "target": API_BASE,
        "thread_id": thread_id,
        "rounds": len(records),
        "valid_samples": len(latencies_f),
        "per_round": records,
        "p50_s": p50,
        "p90_s": p90,
        "min_s": p_min,
        "max_s": p_max,
        "mean_s": mean,
        "gate": {
            "p50_limit_s": GATE_P50_S,
            "p90_limit_s": GATE_P90_S,
            "pass": gate_pass,
        },
        "thinking_visible_rounds": len(thinking_visible),
        "thinking_visible_ratio": thinking_visible_ratio,
        "finish_counts": finish_counts,
        "generated_at": _now_iso(),
    }
    print("[probe] SUMMARY_JSON " + json.dumps(summary, ensure_ascii=False))
    return 0 if latencies_f else 1


if __name__ == "__main__":
    sys.exit(main())
