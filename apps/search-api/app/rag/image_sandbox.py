"""KB 图片作业沙箱客户端（REQ-072/A58，KB 图片管线批 2）。

**与 `code_exec` 的根本区别**：code_exec 跑 LLM 生成的代码，故必须 deny-all 出网；
本模块跑的是**项目内置的固定脚本模板**（非模型生成），因此可以带**恰两条**出网
放行规则：后端中继源 host（lease / content PUT）+ 飞书素材临时下载域
（`internal-api-drive-stream.feishu.cn`）。A3 形态（批 0 探针 P0-3 实证 + 用户裁决
2026-12-08）：Backend 以自有 tenant token 换 24h 单文件 URL 交沙箱，租户 token
零入沙箱；沙箱直连飞书流域名取字节。

安全面（ARCH ADR-022 / §10 R50、R51、R54）：
- 出网放行判据 = **恰两个 host 名**（`NetworkRule` 无端口粒度，P0-1a 实证；`host:port`
  形态静默无效）——AST 哨兵 `test_kb_image_sandbox_sentinels.py` 锁死「图片沙箱创建
  调用 egress 恰两条规则」与「code_exec 创建调用 egress=None 不变」；
- 字节处置全在沙箱：魔数嗅探 → Pillow 解码校验 → 重编码净化（剥 EXIF/XMP/ICC/尾随
  数据、消 polyglot、长边缩到 VLM 上限）→ PUT 中继；后端全程零解码；
- 任务清单经 `files.write_file` 写入（零 shell 内插）；stdout 只出清单 JSON（零凭证、
  异常只打类名）；脚本头部校验 Pillow 版本并随清单回传（audit 面 S13）；
- 瞬态 create 失败（egress sidecar，P0-7 1/6）重试 1 次（E4）；destroy 恒 finally。

契约锚点：data-model §1.23（状态机）、api.md §4.10 内部端点登记（v1.58 `/lease`）、
nacos-config §3 `kb.image`（max_image_mb / sandbox_timeout_s 等）。
"""

import json
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from app.core.config import kb_settings, sandbox_settings

__all__ = [
    "FEISHU_DOWNLOAD_HOST",
    "IMAGE_CREATE_ATTEMPTS",
    "IMAGE_JOB_SCRIPT_NAME",
    "IMAGE_JOB_TASKS_NAME",
    "IMAGE_JOB_WORKDIR",
    "IMAGE_LONG_EDGE_MAX",
    "ImageJobItem",
    "ImageJobOutcome",
    "ImageJobResult",
    "ImageSandboxClient",
    "SandboxJobUnavailable",
    "build_egress_targets",
    "get_image_sandbox_client",
    "parse_job_manifest",
    "relay_host",
    "render_job_script",
]

#: 飞书素材临时下载域的 host（P0-3 实证：batch_get_tmp_download_url 返回该 host）
FEISHU_DOWNLOAD_HOST: str = "internal-api-drive-stream.feishu.cn"
#: 净化件长边上限（VLM/展示用；契约代码常量「净化件长边上限」，不入 Nacos）
IMAGE_LONG_EDGE_MAX: int = 2048
#: create 重试次数（E4：瞬态 egress sidecar 失败 1/6 → 1 次重试）
IMAGE_CREATE_ATTEMPTS: int = 2
#: 沙箱工作目录与文件名（与 code_exec 同 WORKDIR——SDK 默认工作区）
IMAGE_JOB_WORKDIR: str = "/root/workspace"
IMAGE_JOB_SCRIPT_NAME: str = "_kb_image_job.py"
IMAGE_JOB_TASKS_NAME: str = "_kb_image_tasks.json"
#: 单次命令窗裕量（server 到点杀 + 客户端 wait_for 兜底）
_WALL_MARGIN_S: float = 15.0
_MIN_SANDBOX_LIFETIME_S: float = 60.0
_READY_TIMEOUT_S: float = 60.0
_PUT_TIMEOUT_S: float = 60.0


class SandboxJobUnavailable(Exception):
    """沙箱不可用（create 失败重试耗尽 / 命令窗超时）——调用方归一 fail_reason
    `sandbox_unavailable`（零异常 message 外泄：仅类名）。"""


@dataclass(frozen=True)
class ImageJobItem:
    """单图任务（node_id 回填键 + 票据明文——票据只进任务清单文件）。"""

    node_id: str
    ticket: str


@dataclass(frozen=True)
class ImageJobOutcome:
    """单图结果（manifest 解析产物；宽高仅展示用，后端另做值域校验）。"""

    node_id: str
    ok: bool
    reason: str | None = None  # fail_reason 封闭枚举值（map 自 stage）
    size_bytes: int = 0
    width: int | None = None
    height: int | None = None
    sha256: str | None = None
    ext: str | None = None
    content_type: str | None = None


@dataclass(frozen=True)
class ImageJobResult:
    """单文档沙箱作业结果。"""

    ok: bool
    outcomes: tuple[ImageJobOutcome, ...]
    pillow_version: str = ""
    error_kind: str = ""  # 作业级失败类名（零 message）
    duration_ms: int = 0
    partial: bool = False  # True = 作业窗超时（exit_code=-1），前面已处理的结果保留


# ---------------------------------------------------------------------------
# 出网放行（纯函数——AST 哨兵与单测的主判据面）
# ---------------------------------------------------------------------------


def relay_host(relay_origin: str) -> str:
    """中继源 → host 名（`http://host.docker.internal:8300` → `host.docker.internal`）。

    `NetworkRule.target` 只接受 FQDN / 通配域（无端口粒度，P0-1a）——端口/路径一律
    丢弃；非法 URL 回落缺省宿主网关别名。
    """
    raw = (relay_origin or "").strip()
    if not raw:
        return "host.docker.internal"
    parsed = urlsplit(raw if "//" in raw else f"//{raw}")
    host = parsed.hostname
    return host or "host.docker.internal"


def build_egress_targets(relay_origin: str) -> tuple[str, ...]:
    """图片作业沙箱的放行目标（**恰两个 host 名**）——中继源 + 飞书下载域。"""
    return (relay_host(relay_origin), FEISHU_DOWNLOAD_HOST)


def build_network_policy(sdk: Any, relay_origin: str) -> Any:
    """构造带两条 allow 规则的 deny-all 策略（`NetworkRule{action,target}` 逐字）。"""
    rules = [
        sdk.models.sandboxes.NetworkRule(action="allow", target=target)
        for target in build_egress_targets(relay_origin)
    ]
    return sdk.models.sandboxes.NetworkPolicy(default_action="deny", egress=rules)


# ---------------------------------------------------------------------------
# 固定脚本模板（**项目内置、非模型生成**——出网放行的前提）
# ---------------------------------------------------------------------------

# 脚本纪律：零凭证字面量（票据只在任务清单文件里）、异常只打类名、stdout 只出清单
# JSON、Pillow 版本随清单回传（S13 audit）、长边上限/max_image_mb 全部来自任务清单。
JOB_SCRIPT_TEMPLATE = r'''
import io
import json
import hashlib
import sys
import time
import urllib.request
from urllib.parse import urlsplit

EXPECTED_PIL_MAJOR = 13

try:
    from PIL import Image, ImageOps
except Exception as exc:  # noqa: BLE001 - 只打类名；Pillow 缺失 fail-closed
    print(json.dumps({"fatal": "pillow_missing", "items": []}), flush=True)
    sys.exit(0)

if str(getattr(Image, "__version__", "")).split(".")[0] != str(EXPECTED_PIL_MAJOR):
    print(
        json.dumps(
            {"fatal": "pillow_version", "pillow": getattr(Image, "__version__", ""), "items": []}
        ),
        flush=True,
    )
    sys.exit(0)

TASKS_PATH = sys.argv[1]
ALLOWED_DOWNLOAD_HOST = "internal-api-drive-stream.feishu.cn"
MAX_PIXELS = 100_000_000
PNG_SIG = b"\x89PNG\r\n\x1a\n"

_MAGIC = [
    (b"\x89PNG\r\n\x1a\n", "png", "image/png", "PNG"),
    (b"\xff\xd8\xff", "jpg", "image/jpeg", "JPEG"),
    (b"GIF87a", "gif", "image/gif", "GIF"),
    (b"GIF89a", "gif", "image/gif", "GIF"),
    (b"BM", "bmp", "image/bmp", "BMP"),
    (b"II*\x00", "tiff", "image/tiff", "TIFF"),
    (b"MM\x00*", "tiff", "image/tiff", "TIFF"),
]


def sniff(head):
    if head.startswith(PNG_SIG):
        return ("png", "image/png", "PNG")
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ("webp", "image/webp", "WEBP")
    for sig, ext, mime, fmt in _MAGIC:
        if head.startswith(sig):
            return (ext, mime, fmt)
    return None


def read_capped(url, cap, timeout):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(cap + 1)
    if len(data) > cap:
        raise ValueError("oversize")
    if not data:
        raise ValueError("empty")
    return data


def get_json(url, timeout):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(64 * 1024).decode("utf-8"))


def put_bytes(url, data, mime, timeout):
    req = urllib.request.Request(
        url,
        data=data,
        method="PUT",
        headers={"Content-Type": mime, "Content-Length": str(len(data))},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if int(getattr(resp, "status", 0)) != 200:
            raise ValueError("put_status")


def sanitize(raw, long_edge):
    head = raw[:16]
    kind = sniff(head)
    if kind is None:
        raise ValueError("magic")
    _ext, _mime, fmt = kind
    img = Image.open(io.BytesIO(raw))
    if img.format != fmt:
        raise ValueError("format_mismatch")
    if img.size[0] * img.size[1] > MAX_PIXELS:
        raise ValueError("pixels")
    img.load()
    try:
        img.seek(0)
    except EOFError:
        pass
    # 方向标签纠正（P2-2：手机照片不再横躺）——随后重编码剥 EXIF/XMP/ICC/尾随数据
    img = ImageOps.exif_transpose(img)
    has_alpha = img.mode in ("RGBA", "LA") or "transparency" in img.info
    target_mode = "RGBA" if has_alpha else "RGB"
    canvas = Image.new(target_mode, img.size)
    canvas.paste(img.convert(target_mode))
    if max(canvas.size) > long_edge:
        canvas.thumbnail((long_edge, long_edge), Image.LANCZOS)
    out = io.BytesIO()
    if fmt == "JPEG":
        canvas = canvas.convert("RGB")
        canvas.save(out, format="JPEG", quality=85, optimize=True)
        out_ext, out_mime = "jpg", "image/jpeg"
    elif fmt == "WEBP":
        canvas.save(out, format="WEBP", quality=85, method=4)
        out_ext, out_mime = "webp", "image/webp"
    elif fmt == "GIF":
        canvas.convert("RGBA").save(out, format="GIF")
        out_ext, out_mime = "gif", "image/gif"
    else:
        # PNG / TIFF / BMP 统一落 PNG（P2-2：TIFF/BMP 统一转 PNG，content_type 按实际落桶格式声明）
        canvas.save(out, format="PNG", optimize=True)
        out_ext, out_mime = "png", "image/png"
    size = canvas.size
    return out.getvalue(), size[0], size[1], out_ext, out_mime


def main():
    with open(TASKS_PATH, "r", encoding="utf-8") as fh:
        tasks = json.load(fh)
    relay = str(tasks.get("relay_origin", "")).rstrip("/")
    cap = int(tasks.get("max_image_mb", 10)) * 1024 * 1024
    long_edge = int(tasks.get("long_edge_max", 2048))
    max_seconds = float(tasks.get("max_seconds", 0) or 0)
    timeout = 60
    start = time.monotonic()
    deadline = start + max_seconds if max_seconds > 0 else None
    processed = 0
    deadline_reached = False
    for item in tasks.get("items", []):
        if deadline is not None and time.monotonic() > deadline:
            deadline_reached = True
            break
        node_id = str(item.get("node_id", ""))
        ticket = str(item.get("ticket", ""))
        entry = {"node_id": node_id, "status": "failed", "stage": "lease", "error": ""}
        try:
            lease_url = relay + "/internal/kb-image/" + ticket + "/lease"
            url = str(get_json(lease_url, timeout)["url"])
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.hostname != ALLOWED_DOWNLOAD_HOST:
                raise ValueError("lease_host")
            entry["stage"] = "download"
            raw = read_capped(url, cap, timeout)
            # 原图保留（img-OQ-09：审计用；best-effort，不与净化件/字节上限冲突）
            entry["stage"] = "original"
            try:
                put_bytes(
                    relay + "/internal/kb-image/" + ticket + "/original",
                    raw,
                    "application/octet-stream",
                    timeout,
                )
            except Exception:  # noqa: BLE001 - 原图缺失不阻断 stored（后端计数留痕）
                pass
            entry["stage"] = "sanitize"
            data, width, height, ext, mime = sanitize(raw, long_edge)
            entry["stage"] = "put"
            put_bytes(relay + "/internal/kb-image/" + ticket + "/content", data, mime, timeout)
            entry.update(
                status="ok",
                stage="done",
                bytes=len(data),
                width=width,
                height=height,
                sha256=hashlib.sha256(data).hexdigest(),
                ext=ext,
                content_type=mime,
            )
        except Exception as exc:  # noqa: BLE001 - 只打类名（message 常含票据 URL）
            entry["error"] = type(exc).__name__
        # 逐图增量打印（P1-2：超时/到期时已处理结果不丢；每行一个 JSON 对象）
        print(json.dumps(entry), flush=True)
        processed += 1
    print(
        json.dumps(
            {
                "summary": True,
                "pillow": getattr(Image, "__version__", ""),
                "processed": processed,
                "deadline_reached": deadline_reached,
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
'''


def render_job_script() -> str:
    """固定脚本源码（零插值——模板常量本身；任务参数走 JSON 文件）。"""
    return JOB_SCRIPT_TEMPLATE


def render_tasks_payload(
    items: list[ImageJobItem],
    *,
    relay_origin: str,
    max_image_mb: int,
    long_edge_max: int = IMAGE_LONG_EDGE_MAX,
    max_seconds: float | None = None,
) -> str:
    """任务清单 JSON（票据只出现在本载荷；`files.write_file` 写入零 shell 内插）。

    `max_seconds`：脚本自管 deadline（到期主动收尾，逐图增量已打印结果不丢——
    P1-2；服务器到点杀与客户端 wait_for 兜底之外的第二道保险）。
    """
    payload: dict[str, Any] = {
        "relay_origin": relay_origin,
        "max_image_mb": int(max_image_mb),
        "long_edge_max": int(long_edge_max),
        "items": [{"node_id": it.node_id, "ticket": it.ticket} for it in items],
    }
    if max_seconds is not None and max_seconds > 0:
        payload["max_seconds"] = float(max_seconds)
    return json.dumps(payload, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 清单解析（后端不信任回传：宽高仅展示、字节数/sha256 以后端自计为准）
# ---------------------------------------------------------------------------

_STAGE_TO_REASON = {
    "lease": "download_failed",
    "download": "download_failed",
    "sanitize": "image_invalid",
    "put": "store_failed",
}


def parse_job_manifest(stdout: str) -> tuple[list[ImageJobOutcome], str]:
    """解析脚本 stdout 的清单行 → `(outcomes, pillow_version)`。

    P1-2：脚本逐图增量打印 JSONL（每图一行）+ 末尾 summary 行——本函数解析**全部**
    清单行（非仅末行），超时/到期时前面已处理的结果不丢。兼容旧单行 `{"items":[...]}`
    形态（回归安全）。无法解析的行忽略（调用方按「清单缺失」逐图归失败，不抛）。
    """
    outcomes: list[ImageJobOutcome] = []
    pillow = ""
    for line in (stdout or "").strip().splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        if isinstance(payload.get("pillow"), str) and payload["pillow"]:
            pillow = payload["pillow"]
        raw_items = payload.get("items")
        if isinstance(raw_items, list):
            for entry in raw_items:
                outcome = _parse_outcome_entry(entry)
                if outcome is not None:
                    outcomes.append(outcome)
        elif "node_id" in payload:
            outcome = _parse_outcome_entry(payload)
            if outcome is not None:
                outcomes.append(outcome)
    return outcomes, pillow


def _parse_outcome_entry(entry: Any) -> ImageJobOutcome | None:
    if not isinstance(entry, dict):
        return None
    ok = entry.get("status") == "ok"
    reason = None
    if not ok:
        reason = _STAGE_TO_REASON.get(str(entry.get("stage") or ""), "store_failed")
    return ImageJobOutcome(
        node_id=str(entry.get("node_id") or ""),
        ok=ok,
        reason=reason,
        size_bytes=_as_int(entry.get("bytes")) or 0,
        width=_as_int(entry.get("width")),
        height=_as_int(entry.get("height")),
        sha256=str(entry.get("sha256") or "") or None,
        ext=str(entry.get("ext") or "") or None,
        content_type=str(entry.get("content_type") or "") or None,
    )


def manifest_fatal(stdout: str) -> str | None:
    """脚本头部 fatal 标记（Pillow 缺失/主版本不符——fail-closed，§S13）。

    返回 fatal 值（`pillow_missing` / `pillow_version`）；无 fatal 行 / 不可解析 → None。
    """
    for line in (stdout or "").strip().splitlines():
        line = line.strip()
        if not line.startswith("{") or "fatal" not in line:
            continue
        try:
            payload = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict) and payload.get("fatal"):
            return str(payload["fatal"])
    return None


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# SDK seam（模块级函数：unit 全 mock 缝；importlib 运行期解析——code_exec 先例）
# ---------------------------------------------------------------------------


def _load_sdk() -> Any:
    import importlib

    return importlib.import_module("opensandbox")


async def _create_sandbox(
    *,
    api_key: str,
    domain: str,
    image: str,
    lifetime_s: float,
    ready_timeout_s: float,
    network_policy: Any,
) -> Any:
    """临时沙箱创建（**唯一带 egress 放行的创建调用**——AST 哨兵锁死恰两条规则）。"""
    sdk = _load_sdk()
    return await sdk.sandbox.Sandbox.create(
        image=image,
        timeout=timedelta(seconds=lifetime_s),
        ready_timeout=timedelta(seconds=ready_timeout_s),
        network_policy=network_policy,
        connection_config=sdk.config.ConnectionConfig(
            api_key=api_key,
            domain=domain,
            protocol="http",
            use_server_proxy=True,
        ),
    )


async def _write_file(sandbox: Any, path: str, data: str) -> None:
    await sandbox.files.write_file(path=path, data=data)


async def _run_command(sandbox: Any, command: str, *, timeout_s: float, workdir: str) -> Any:
    sdk = _load_sdk()
    opts = sdk.models.execd.RunCommandOpts(
        timeout=timedelta(seconds=timeout_s),
        working_directory=workdir,
    )
    return await sandbox.commands.run(command, opts=opts)


async def _destroy(sandbox: Any) -> None:
    await sandbox.destroy()


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------


class ImageSandboxClient:
    """单文档一沙箱的图片作业客户端（create→写脚本/清单→执行→destroy finally）。"""

    def __init__(
        self,
        *,
        api_key: str,
        domain: str,
        image: str,
        timeout_s: float,
    ) -> None:
        self._api_key = api_key
        self._domain = domain
        self._image = image
        self._timeout_s = float(timeout_s)

    async def run_job(
        self,
        items: list[ImageJobItem],
        *,
        relay_origin: str,
        max_image_mb: int,
        long_edge_max: int = IMAGE_LONG_EDGE_MAX,
    ) -> ImageJobResult:
        """执行单文档图片作业（空清单直返 ok=True，零沙箱创建）。"""
        started = time.monotonic()
        if not items:
            return ImageJobResult(ok=True, outcomes=())

        sdk = _load_sdk()
        policy = build_network_policy(sdk, relay_origin)
        lifetime = max(self._timeout_s + _WALL_MARGIN_S, _MIN_SANDBOX_LIFETIME_S)
        # 脚本自管 deadline 略早于命令窗口/沙箱生命周期——到期主动收尾汇总（P1-2）
        script_deadline_s = max(1.0, self._timeout_s - 3.0)

        sandbox = None
        last_exc: Exception | None = None
        for _attempt in range(IMAGE_CREATE_ATTEMPTS):
            try:
                sandbox = await _create_sandbox(
                    api_key=self._api_key,
                    domain=self._domain,
                    image=self._image,
                    lifetime_s=lifetime,
                    ready_timeout_s=_READY_TIMEOUT_S,
                    network_policy=policy,
                )
                break
            except Exception as exc:  # noqa: BLE001 —— 瞬态 sidecar 失败重试 1 次
                last_exc = exc
                sandbox = None
        if sandbox is None:
            raise SandboxJobUnavailable(
                f"图片沙箱创建失败：{type(last_exc).__name__ if last_exc else 'unknown'}"
            )

        try:
            script_path = f"{IMAGE_JOB_WORKDIR}/{IMAGE_JOB_SCRIPT_NAME}"
            tasks_path = f"{IMAGE_JOB_WORKDIR}/{IMAGE_JOB_TASKS_NAME}"
            await _write_file(sandbox, script_path, render_job_script())
            await _write_file(
                sandbox,
                tasks_path,
                render_tasks_payload(
                    items,
                    relay_origin=relay_origin,
                    max_image_mb=max_image_mb,
                    long_edge_max=long_edge_max,
                    max_seconds=script_deadline_s,
                ),
            )
            try:
                execution = await _run_command(
                    sandbox,
                    f"python3 {script_path} {tasks_path}",
                    timeout_s=self._timeout_s,
                    workdir=IMAGE_JOB_WORKDIR,
                )
            except Exception as exc:  # noqa: BLE001 —— 命令窗失败=作业不可用
                raise SandboxJobUnavailable(
                    f"图片沙箱命令失败：{type(exc).__name__}"
                ) from exc
            stdout = str(getattr(execution, "text", "") or "")
            fatal = manifest_fatal(stdout)
            if fatal is not None:
                raise SandboxJobUnavailable(f"图片沙箱 Pillow 不可用：{fatal}")
            exit_code = getattr(execution, "exit_code", 0)
            outcomes, pillow_version = parse_job_manifest(stdout)
            partial = exit_code == -1
            if not outcomes and exit_code not in (0, None):
                # 超时/异常退出且零清单——作业不可用（不误读「全绿」）
                raise SandboxJobUnavailable(
                    f"图片沙箱作业退出码 {exit_code} 且无清单"
                )
            return ImageJobResult(
                ok=bool(outcomes),
                outcomes=tuple(outcomes),
                pillow_version=pillow_version,
                duration_ms=int((time.monotonic() - started) * 1000),
                partial=partial,
            )
        finally:
            try:
                await _destroy(sandbox)
            except Exception:  # noqa: BLE001 —— 清理失败不掩盖主结果
                pass


def get_image_sandbox_client(timeout_s: float) -> ImageSandboxClient:
    """生产形态入口（凭证只从 settings 单例读；SecretStr 取值仅进 SDK 连接面）。"""
    return ImageSandboxClient(
        api_key=sandbox_settings.open_sandbox_api_key.get_secret_value(),
        domain=_domain_of(sandbox_settings.api_base_url),
        image=sandbox_settings.image,
        timeout_s=timeout_s,
    )


def _domain_of(base_url: str) -> str:
    """`http://127.0.0.1:8801` → `127.0.0.1:8801`（ConnectionConfig.domain 形态）。"""
    parsed = urlsplit(str(base_url))
    return parsed.netloc or str(base_url)


def get_relay_origin() -> str:
    """沙箱视角的后端中继源（`.env KB_IMAGE_RELAY_ORIGIN`，契约 §3 v1.63）。"""
    return kb_settings.image_relay_origin
