"""code_exec：OpenSandbox 代码执行工具（M4 批次 1 段 1——REQ-023 执行面客户端与收割链）。

职责边界（段 1）：临时沙箱生命周期（create→脚本写入→执行→产物收割→destroy）+
Agent Spec 四键参数消费 + 错误分类 + basename 白名单与锚定校验。**deep 图接线/
stage 帧发射/errors[] 留痕/产物行登记归段 2**——本模块零 SSE 信号、零 DB、零图依赖。

SDK 选型（盘点 decision 2026-11-29）：官方 pypi ``opensandbox==1.1.1``（与 server
release-1.1.0 同 release 线精确锁版）。活体前提探针 8/8 过（2026-11-29，server
release-1.1.0 @127.0.0.1:8801）：create(resource 限幅生效)→commands.run(exit_code/
text)→files.list_directory(条目 size 元数据)→files.read_bytes(逐字节一致)→
get_file_info(size 对账)→destroy(零容器残留)；命令超时活体形态 = ``exit_code=-1``
+ ``error.name='CommandExecError'`` + ``error.traceback=['signal: killed']``（server
到点杀、非 Python 异常——超时分类据此）。

**非零退出 ≠ 超时（2026-11-30 活体实证，M4 A11 真轮根因）**：execd 对**任何**
非零退出都回 ``exit_code=N`` + ``error(CommandExecError, value='N', traceback=
['exit status N'])``——``error.name`` 不携带超时语义，仅 ``exit_code=-1 ∧
traceback 含 'signal: killed'`` 才是到点杀签名。脚本失败（ImportError 等）走
ok=False + 照常收割（部分产物可下），分类 ``code_exec_command_error``。SDK import 走运行期 importlib
（``artifact_service._default_minio_client_factory`` 同款先例——导入期不阻塞应用
启动、单测缺包环境可 mock 不红）。

超时双窗（盘点 decision 14 段 1 侧）：命令窗 = ``RunCommandOpts(timeout=timeout_s)``
（server 到点杀）；客户端 ``asyncio.wait_for(timeout_s + _WALL_MARGIN_S)`` 兜底
（防 SDK 挂起；两条路径同分类 ``CodeExecutionTimeoutError``）。**轮级预留给公式
（remaining − (ENVELOPE+MARGIN)）归段 2 deep 节点在调用前套用**——本客户端只消费
调用方传入的已决超时窗。

产物收割（OQ-38：./data/sandbox 为事实源）：执行完成后 ``list_directory``（out 目录，
depth=1）→ 逐文件 basename 白名单校验 → ``read_bytes`` → 写宿主
``{artifacts_dir}/threads/{thread_id}/artifacts/turn{turn_id 前 8 位}/{basename}``；
单文件失败逐条收集（result.failures）不整体中断（技能 §六规则 3）；filename 登记
形态 = ``artifacts/{basename}``（api.md §5.2 冻结例前缀）。安全面：rel_path 全代码
生成（uuid 截断 + 白名单 basename、零用户输入路径片段），落盘前二次锚定校验；沙箱
路径常量零插值；API key 只经 settings 单例读取（SecretStr），零打印零字面量。
"""

import asyncio
import importlib
import mimetypes
import re
import time
import uuid as uuid_module
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from app.core.config import sandbox_settings
from app.core.logger import BusinessLog

__all__ = [
    "ArtifactValidationError",
    "CodeExecDisabledError",
    "CodeExecError",
    "CodeExecResult",
    "CodeExecutionFailedError",
    "CodeExecutionTimeoutError",
    "CollectedArtifact",
    "DEFAULT_CPU_LIMIT",
    "DEFAULT_EXEC_TIMEOUT_S",
    "DEFAULT_MEM_LIMIT_MB",
    "DEFAULT_SANDBOX_IMAGE",
    "OUTPUT_DIR_NAME",
    "SandboxCodeClient",
    "SandboxUnavailableError",
    "WORKDIR",
    "artifact_display_name",
    "artifact_rel_path",
    "execute_code",
    "guess_content_type",
    "is_code_exec_enabled",
    "MAX_ARTIFACT_FILE_BYTES",
    "MAX_ARTIFACT_FILES",
    "MAX_ARTIFACT_TOTAL_BYTES",
    "register_code_artifacts",
    "resolve_code_exec_params",
    "sanitize_artifact_basename",
    "stderr_head",
]

# ---- 代码常量（OQ-6 IMAGES_MAX_COUNT 先例：与环境无关的纯逻辑值）----

#: 沙箱基线镜像（S0 宿主既有镜像，scripts/infra_smoke/sandbox_smoke.py 实证在位；
#: python3.13+node+uv、工作目录 /root/workspace）。仅作**缺省值**——生产装配经
#: ``sandbox_settings.image``（SANDBOX_IMAGE env）读取，便于派生镜像（图表依赖
#: matplotlib/numpy/pandas 叠装，deploy/sandbox/Dockerfile.python-node）以 1.1+ tag
#: 覆盖而不动基线（升级纪律见该 Dockerfile 头注）。本常量同时是 SandboxCodeClient
#: 构造缺省（单测直连零 settings 依赖的测试缝）。
DEFAULT_SANDBOX_IMAGE: str = "opensandbox-python-node:1.0"

#: spec.deep.code_exec_timeout_s / code_exec_cpu_limit / code_exec_mem_limit_mb
#: 缺省回落（nacos-config.md §3 v1.5 契约初值 = defaults.py:199-202）
DEFAULT_EXEC_TIMEOUT_S: float = 120.0
DEFAULT_CPU_LIMIT: float = 1.0
DEFAULT_MEM_LIMIT_MB: int = 1024

#: 沙箱内工作目录与产物子目录（技能 §七目录契约：/root/workspace 为正式读写域）
WORKDIR: str = "/root/workspace"
OUTPUT_DIR_NAME: str = "out"
SCRIPT_NAME: str = "_ai_search_exec.py"

#: 就绪等待与沙箱存活缓冲（存活=create 的 timeout 参数，仅兜底——destroy 恒 finally）
READY_TIMEOUT_S: float = 60.0
_LIFETIME_MARGIN_S: float = 15.0
#: 沙箱存活下限（server 侧契约：body.timeout ≥ 60s，低于即 HTTP 422——integration
#: 活体实证 2026-11-29，timeout_s=30+15=45 被拒；下限兜底保短窗执行可创建）
_MIN_SANDBOX_LIFETIME_S: float = 60.0
#: 客户端命令窗兜底裕量（wait_for；server 到点杀先行，本值为防 SDK 挂起的最后防线）
_WALL_MARGIN_S: float = 5.0

#: stdout 回传截断（deep writer 注入块消费面在段 2；此处先钉上限防 OOM）
STDOUT_HEAD_MAX_CHARS: int = 4000
#: stderr 回传截断（诊断面：AgentLog WARN 带 stderr 头部——不进 writer 注入块/用户可见面）
STDERR_HEAD_MAX_CHARS: int = 2000

#: 产物 basename 白名单（盘点 decision 16：A-Za-z0-9._-、≤128、禁路径分隔符与 ..）
ARTIFACT_BASENAME_MAX_CHARS: int = 128
_SAFE_BASENAME_RE: re.Pattern[str] = re.compile(r"[^A-Za-z0-9._-]")

#: 收割三重上限（评审修复轮 F6）：单文件/文件数/累计字节——LLM 代码可在 out/
#: 写超大/超多文件致宿主内存峰值与磁盘耗尽；list_directory size 元数据门控在
#: read_bytes 之前（零读零内存峰值）。代码常量（OQ-6 先例——与环境无关纯逻辑值）
MAX_ARTIFACT_FILE_BYTES: int = 8 * 1024 * 1024   # 单文件 8MB
MAX_ARTIFACT_FILES: int = 20                      # 单轮产物文件数
MAX_ARTIFACT_TOTAL_BYTES: int = 64 * 1024 * 1024  # 单轮累计 64MB

#: rel_path 锚定校验（artifact_service.py:83-90 同构——纵深防御双保险的第二道）
_ANCHOR_MESSAGE = "产物路径逃逸锚定目录"


# ---- 错误分类（REQ-023「失败不阻断报告」：段 2 deep 节点按 CodeExecError 基类捕获
#      转 stage(code_exec, failed) + errors[] 留痕；本层只分类不吞）----


class CodeExecError(Exception):
    """code_exec 域错误基类（kind 供段 2 errors[] 留痕取值）。"""

    kind: str = "code_exec_error"


class SandboxUnavailableError(CodeExecError):
    """沙箱服务不可达/创建失败（server down、鉴权拒、网络错误、就绪超时）。"""

    kind = "code_exec_unavailable"


class CodeExecutionTimeoutError(CodeExecError):
    """执行窗超时（server 到点杀 CommandExecError 形态或 wait_for 兜底触发）。"""

    kind = "code_exec_timeout"


class CodeExecutionFailedError(CodeExecError):
    """执行器报错（非超时形态的 ExecutionError——防御分支）。"""

    kind = "code_exec_command_error"


class ArtifactValidationError(CodeExecError):
    """产物路径/文件名校验失败（白名单外或锚定逃逸——防御性编程错误）。"""

    kind = "code_exec_artifact_invalid"


class CodeExecDisabledError(CodeExecError):
    """连接总闸关闭（SANDBOX_ENABLED=false）时调用执行面——调用方门禁失位。"""

    kind = "code_exec_disabled"


# ---- 数据结构 ----


@dataclass(frozen=True)
class CollectedArtifact:
    """收割产物条目（filename 登记形态沿 api.md §5.2 冻结例前缀 artifacts/*）。"""

    filename: str  # 登记展示形态：artifacts/{basename}
    rel_path: str  # 相对 SANDBOX_ARTIFACTS_DIR：threads/{tid}/artifacts/turn{8}/{basename}
    sandbox_path: str  # 沙箱内绝对路径（审计面）
    size_bytes: int
    content_type: str


@dataclass
class CodeExecResult:
    """一次执行的结果（ok=False 时不抛异常——失败语义由调用方〔段 2 节点〕转时间线标注）。"""

    ok: bool
    exit_code: int | None
    stdout: str
    artifacts: list[CollectedArtifact] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)  # 逐文件收割失败（basename 级）
    stderr: str = ""  # stderr 头部（诊断面；仅日志消费，零用户可见回显）
    duration_ms: int = 0
    sandbox_id: str = ""


# ---- 参数解析（spec.deep 四键经 config_center spec 轮内快照——deep_guards._deep_section
#      同构「结构非法视同缺失、guard 不抛」口径）----


def deep_code_exec_section(spec: Any) -> dict[str, Any]:
    """spec.deep 节提取（非 Mapping 视同缺失）。"""
    if isinstance(spec, Mapping):
        section = spec.get("deep")
        if isinstance(section, dict):
            return section
    return {}


def _positive_float(raw: Any, default: float, floor: float = 0.0) -> float:
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return value if value > floor else default


def _positive_int(raw: Any, default: int, floor: int = 0) -> int:
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return value if value > floor else default


def resolve_code_exec_params(spec: Any) -> tuple[float, float, int]:
    """spec.deep.code_exec 四键解析 → (timeout_s, cpu_limit, mem_limit_mb)。

    缺失/非法回落契约初值（120s / 1.0 核 / 1024MB，nacos-config.md:249-252）；
    guard 不抛（deep_guards 同款口径）。
    """
    section = deep_code_exec_section(spec)
    timeout_s = _positive_float(section.get("code_exec_timeout_s"), DEFAULT_EXEC_TIMEOUT_S)
    cpu_limit = _positive_float(section.get("code_exec_cpu_limit"), DEFAULT_CPU_LIMIT)
    mem_limit_mb = _positive_int(section.get("code_exec_mem_limit_mb"), DEFAULT_MEM_LIMIT_MB)
    return timeout_s, cpu_limit, mem_limit_mb


def is_code_exec_enabled(spec: Any) -> bool:
    """双开关相与（盘点 decision 13）：.env SANDBOX_ENABLED（连接总闸）∧
    spec.deep.code_exec_enabled（Agent Spec 行为开关热更）——任一关闭=False。"""
    if not sandbox_settings.enabled:
        return False
    section = deep_code_exec_section(spec)
    return section.get("code_exec_enabled") is True


# ---- 产物文件名与路径（盘点 decision 7/8/16）----


def sanitize_artifact_basename(raw: str) -> str:
    """basename 白名单归一：非 [A-Za-z0-9._-] 字符替换 _、截断 128（有扩展名时截
    主名保扩展名尾段）、'.'/'..' 与空串回落 'artifact'、首尾点剔除。"""
    cleaned = _SAFE_BASENAME_RE.sub("_", raw).strip(".")
    if cleaned in ("", ".", ".."):
        return "artifact"
    if len(cleaned) > ARTIFACT_BASENAME_MAX_CHARS:
        head, dot, tail = cleaned.rpartition(".")
        if dot and head:
            extension = dot + tail
            stem_budget = max(1, ARTIFACT_BASENAME_MAX_CHARS - len(extension))
            cleaned = head[:stem_budget] + extension
        else:
            cleaned = cleaned[:ARTIFACT_BASENAME_MAX_CHARS]
    return cleaned


def artifact_display_name(basename: str) -> str:
    """filename 登记形态：artifacts/{basename}（api.md §5.2 冻结例前缀，示意钉注见契约批）。"""
    return f"artifacts/{basename}"


def artifact_rel_path(thread_id: str, turn_id: str, basename: str) -> str:
    """rel_path：threads/{thread_id}/artifacts/turn{turn_id 前 8 位}/{basename}（OQ-7
    目录口径内子目录细化）。thread_id/turn_id 须为 uuid 形态（防路径片段注入——非
    hex/连字符形态直接拒绝）。"""
    if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", thread_id) or not re.fullmatch(
        r"[0-9a-fA-F-]{8,64}", turn_id
    ):
        raise ArtifactValidationError(
            f"thread_id/turn_id 非 uuid 形态：{thread_id!r}/{turn_id!r}"
        )
    return f"threads/{thread_id}/artifacts/turn{turn_id[:8]}/{basename}"


def guess_content_type(basename: str) -> str:
    """content_type 推断（mimetypes；未知回落 application/octet-stream）。"""
    guessed, _ = mimetypes.guess_type(basename)
    if guessed:
        return guessed
    if basename.endswith(".md"):
        return "text/markdown"  # mimetypes 对 .md 平台差异回落（py3.12 裸环境可能无）
    return "application/octet-stream"


def _resolve_under_base(base: Path, rel_path: str) -> Path:
    """产物路径锚定（artifact_service._resolve_artifact_path 同构：resolve 后必须位于
    base 之下——穿越/绝对路径形态拒绝）。"""
    base_resolved = base.resolve()
    target = (base_resolved / rel_path).resolve()
    if not target.is_relative_to(base_resolved):
        raise ArtifactValidationError(f"{_ANCHOR_MESSAGE}：{rel_path!r}")
    return target


# ---- SDK seam（模块级函数：unit 全 mock 缝；importlib 运行期解析——minio 先例）----


def _load_sdk() -> Any:
    return importlib.import_module("opensandbox")


def _cpu_quantity(cpu_limit: float) -> str:
    """K8s 形态 CPU 量字符串：整数值去小数尾（1.0→"1"——活体探针实证形态）。"""
    return str(int(cpu_limit)) if float(cpu_limit).is_integer() else str(cpu_limit)


async def _create_sandbox(
    *,
    api_key: str,
    domain: str,
    image: str,
    lifetime_s: float,
    ready_timeout_s: float,
    cpu_limit: float,
    mem_limit_mb: int,
) -> Any:
    """临时沙箱创建（resource 限幅直接映射 Agent Spec 四键中资源两键）。

    **出网面（评审修复轮 F4【high】）**：必须携带 deny-all egress 策略
    （NetworkPolicy(default_action="deny", egress=None)——无放行规则全拒），
    否则动态沙箱挂 Docker 默认 bridge 全量出网：LLM 生成代码可外联互联网与
    宿主全栈（活体实证 external/host.docker.internal:8300/:8801/:8081 全
    REACHABLE）；「不得联网」提示词仅为软约束，策略面才是硬边界（与 B15
    「包裹为隔离面、话术为辅助」同构）。[egress] 代理镜像在 toml 已配置。
    """
    sdk = _load_sdk()
    network_policy = sdk.models.sandboxes.NetworkPolicy(default_action="deny", egress=None)
    return await sdk.sandbox.Sandbox.create(
        image=image,
        timeout=timedelta(seconds=lifetime_s),
        ready_timeout=timedelta(seconds=ready_timeout_s),
        resource={"cpu": _cpu_quantity(cpu_limit), "memory": f"{mem_limit_mb}Mi"},
        network_policy=network_policy,
        connection_config=sdk.config.ConnectionConfig(
            api_key=api_key,
            domain=domain,
            protocol="http",
            use_server_proxy=True,  # 客户端不直连动态沙箱端口（统一经 server 代理——技能 §四）
        ),
    )


async def _write_file(sandbox: Any, path: str, data: str) -> None:
    """脚本/文件写入沙箱（files API 非 shell 内插——零转义面；SDK 已在 create seam 装载）。"""
    await sandbox.files.write_file(path=path, data=data)


async def _run_command(sandbox: Any, command: str, *, timeout_s: float, workdir: str) -> Any:
    sdk = _load_sdk()
    opts = sdk.models.execd.RunCommandOpts(
        timeout=timedelta(seconds=timeout_s),
        working_directory=workdir,
    )
    return await sandbox.commands.run(command, opts=opts)


async def _list_dir(sandbox: Any, path: str) -> list[Any]:
    sdk = _load_sdk()
    entries = await sandbox.files.list_directory(
        sdk.models.filesystem.DirectoryListEntry(path=path, depth=1)
    )
    return list(entries)


async def _read_bytes(sandbox: Any, path: str) -> bytes:
    return await sandbox.files.read_bytes(path)


async def _destroy(sandbox: Any) -> None:
    await sandbox.destroy()


def _timeout_error_signature(execution: Any) -> bool:
    """server 到点杀签名（活体探针实证）：``exit_code == -1`` ∧ traceback 含
    ``signal: killed``。

    **不看 ``error.name``**：execd 对任何非零退出都回 ``CommandExecError``（脚本
    ImportError 秒败同样带此名）——按 name 判会把脚本失败误判超时（M4 A11 真轮
    根因：收割前上抛、部分产物丢失、kind 误报 code_exec_timeout）。"""
    if getattr(execution, "exit_code", None) != -1:
        return False
    error = getattr(execution, "error", None)
    if error is None:
        return False
    traceback = getattr(error, "traceback", None) or []
    if isinstance(traceback, str):
        traceback = [traceback]
    return any("signal: killed" in str(line) for line in traceback)


def stderr_head(execution: Any) -> str:
    """execution.logs.stderr 逐条 text 拼接后截断（缺失/异常形态回落空串，不抛）。"""
    try:
        logs = getattr(execution, "logs", None)
        messages = getattr(logs, "stderr", None) or []
        text = "".join(str(getattr(message, "text", "") or "") for message in messages)
    except Exception:  # noqa: BLE001 —— 诊断面取值失败不影响主结果
        return ""
    return text.strip()[:STDERR_HEAD_MAX_CHARS]


# ---- 客户端 ----


class SandboxCodeClient:
    """OpenSandbox 临时沙箱执行客户端（每执行一沙箱、用完即销毁——盘点 decision 3）。

    构造参数显式注入（api_key/domain/artifacts_dir/image）——生产装配走
    :func:`execute_code` 包装（settings 单例读取）；单测直接构造零 settings 依赖。
    """

    def __init__(
        self,
        *,
        api_key: str,
        domain: str,
        artifacts_dir: str | Path,
        image: str = DEFAULT_SANDBOX_IMAGE,
    ) -> None:
        self._api_key = api_key
        self._domain = domain
        self._artifacts_dir = Path(artifacts_dir)
        self._image = image

    async def run_code(
        self,
        *,
        code: str,
        thread_id: str,
        turn_id: str,
        timeout_s: float,
        cpu_limit: float,
        mem_limit_mb: int,
    ) -> CodeExecResult:
        """执行一段 Python 脚本并收割 {workdir}/{out} 下产物。

        失败语义：create 失败/命令超时抛 :class:`SandboxUnavailableError` /
        :class:`CodeExecutionTimeoutError`（调用方捕获转时间线标注）；命令非零退出
        **不抛**——ok=False + 已产出产物照常收割（REQ-023 部分产物可下语义；
        SDK 对非零退出附带 CommandExecError——仅 exit=-1 ∧ signal: killed 判超时，
        不按 error 是否存在判）。
        destroy 恒 finally（清理失败仅告警，不掩盖主结果）。
        """
        started = time.monotonic()
        exec_timeout = _positive_float(timeout_s, DEFAULT_EXEC_TIMEOUT_S)
        sandbox = None
        try:
            sandbox = await _create_sandbox(
                api_key=self._api_key,
                domain=self._domain,
                image=self._image,
                lifetime_s=max(exec_timeout + _LIFETIME_MARGIN_S, _MIN_SANDBOX_LIFETIME_S),
                ready_timeout_s=READY_TIMEOUT_S,
                cpu_limit=cpu_limit,
                mem_limit_mb=mem_limit_mb,
            )
        except Exception as exc:  # noqa: BLE001 —— 网络/鉴权/资源类异常统一分类不可用
            raise SandboxUnavailableError(
                f"沙箱创建失败：{type(exc).__name__}: {str(exc)[:200]}"
            ) from exc

        try:
            out_dir = f"{WORKDIR}/{OUTPUT_DIR_NAME}"
            script_path = f"{WORKDIR}/{SCRIPT_NAME}"
            await _write_file(sandbox, script_path, code)
            try:
                execution = await asyncio.wait_for(
                    _run_command(
                        sandbox,
                        f"mkdir -p {out_dir} && python3 {script_path}",
                        timeout_s=exec_timeout,
                        workdir=WORKDIR,
                    ),
                    timeout=exec_timeout + _WALL_MARGIN_S,
                )
            except TimeoutError as exc:  # py3.11+ asyncio.TimeoutError == builtin TimeoutError
                raise CodeExecutionTimeoutError(
                    f"执行窗超时（{exec_timeout:.0f}s）——wait_for 兜底触发"
                ) from exc
            if _timeout_error_signature(execution):
                raise CodeExecutionTimeoutError(
                    f"执行窗超时（{exec_timeout:.0f}s）——server 到点终止"
                )
            exit_code = getattr(execution, "exit_code", None)
            error = getattr(execution, "error", None)
            if error is not None and exit_code in (None, 0):
                # 执行器报错却无失败退出码（流断致 exit 缺失等）——状态不明，不收割
                raise CodeExecutionFailedError(
                    f"执行器报错：{getattr(error, 'name', 'unknown')}"
                )
            stdout = str(getattr(execution, "text", "") or "")[:STDOUT_HEAD_MAX_CHARS]
            stderr = stderr_head(execution)

            artifacts, failures = await self._harvest(sandbox, thread_id, turn_id)
            return CodeExecResult(
                ok=exit_code == 0,
                exit_code=exit_code,
                stdout=stdout,
                artifacts=artifacts,
                failures=failures,
                stderr=stderr,
                duration_ms=int((time.monotonic() - started) * 1000),
                sandbox_id=str(getattr(sandbox, "id", "")),
            )
        finally:
            await self._destroy_quietly(sandbox)

    # ---- 收割 ----

    async def _harvest(
        self, sandbox: Any, thread_id: str, turn_id: str
    ) -> tuple[list[CollectedArtifact], list[str]]:
        """list_directory(depth=1) → 逐文件白名单校验 → read_bytes → 宿主落盘。

        **三重收割上限（评审修复轮 F6）**：单文件字节/文件数/累计字节——LLM 代码
        可在 out/ 写超大/超多文件，零上限=read_bytes 整读进进程内存+宿主磁盘耗尽
        面；list_directory 条目自带 size 元数据，门控在 read_bytes 之前（零读零
        内存峰值），超限逐条留痕 failures 不中断（技能 §六规则 3 同款）。
        """
        out_dir = f"{WORKDIR}/{OUTPUT_DIR_NAME}"
        artifacts: list[CollectedArtifact] = []
        failures: list[str] = []
        try:
            entries = await _list_dir(sandbox, out_dir)
        except Exception as exc:  # noqa: BLE001 —— 目录列举失败=零收割不中断主结果
            failures.append(f"<list_directory>: {type(exc).__name__}: {str(exc)[:120]}")
            return artifacts, failures

        base = self._artifacts_dir
        total_bytes = 0
        for entry in entries:
            entry_path = str(getattr(entry, "path", ""))
            entry_type = getattr(entry, "entry_type", None)
            if entry_type == "directory":
                continue
            basename_raw = entry_path.rsplit("/", 1)[-1]
            if basename_raw == SCRIPT_NAME:
                continue  # 执行器脚本自身不是产物
            try:
                entry_size = int(getattr(entry, "size", 0) or 0)
                if entry_size > MAX_ARTIFACT_FILE_BYTES:
                    raise ValueError(
                        f"单文件超上限（{entry_size} > {MAX_ARTIFACT_FILE_BYTES} 字节）"
                    )
                if len(artifacts) >= MAX_ARTIFACT_FILES:
                    raise ValueError(
                        f"产物文件数超上限（> {MAX_ARTIFACT_FILES}）"
                    )
                if total_bytes + entry_size > MAX_ARTIFACT_TOTAL_BYTES:
                    raise ValueError(
                        f"累计字节超上限（> {MAX_ARTIFACT_TOTAL_BYTES}）"
                    )
                basename = sanitize_artifact_basename(basename_raw)
                rel_path = artifact_rel_path(thread_id, turn_id, basename)
                data = await _read_bytes(sandbox, entry_path)
                target = _resolve_under_base(base, rel_path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                total_bytes += len(data)
                artifacts.append(
                    CollectedArtifact(
                        filename=artifact_display_name(basename),
                        rel_path=rel_path,
                        sandbox_path=entry_path,
                        size_bytes=len(data),
                        content_type=guess_content_type(basename),
                    )
                )
            except Exception as exc:  # noqa: BLE001 —— 逐文件失败收集不中断（技能 §六规则 3）
                failures.append(f"{basename_raw}: {type(exc).__name__}: {str(exc)[:120]}")
        return artifacts, failures

    async def _destroy_quietly(self, sandbox: Any) -> None:
        if sandbox is None:
            return
        try:
            await _destroy(sandbox)
        except Exception as exc:  # noqa: BLE001 —— 清理失败仅告警（best-effort，D-04 形态）
            BusinessLog(
                message=f"临时沙箱销毁失败（best-effort，孤儿容器挂二期治理）：{exc}",
                action="code_exec 沙箱销毁",
                entity="sandbox",
                entity_id=str(getattr(sandbox, "id", ""))[:36],
            ).warning()


# ---- 工具包装（段 2 deep 节点消费入口）----


async def execute_code(
    *,
    spec: Any,
    code: str,
    thread_id: str,
    turn_id: str,
    timeout_s: float | None = None,
) -> CodeExecResult:
    """code_exec 工具入口：开关门禁 → 四键解析 → 客户端执行。

    timeout_s 显式传入时优先（段 2 deep 节点按轮级预留给公式折算后传入）；缺省读
    spec.deep.code_exec_timeout_s。连接总闸关闭抛 :class:`CodeExecDisabledError`
    （调用方门禁失位是编程错误面——is_code_exec_enabled 先行判定）。
    """
    if not sandbox_settings.enabled:
        raise CodeExecDisabledError("SANDBOX_ENABLED=false——连接总闸关闭（段 2 门禁先行判定）")
    resolved_timeout, cpu_limit, mem_limit_mb = resolve_code_exec_params(spec)
    effective_timeout = float(timeout_s) if timeout_s is not None else resolved_timeout
    client = SandboxCodeClient(
        api_key=sandbox_settings.open_sandbox_api_key.get_secret_value(),
        domain=_domain_of(sandbox_settings.api_base_url),
        artifacts_dir=sandbox_settings.artifacts_dir,
        # SANDBOX_IMAGE env 化（修复批）：生产装配读 settings，缺省=基线常量
        image=sandbox_settings.image,
    )
    return await client.run_code(
        code=code,
        thread_id=thread_id,
        turn_id=turn_id,
        timeout_s=effective_timeout,
        cpu_limit=cpu_limit,
        mem_limit_mb=mem_limit_mb,
    )


def _domain_of(base_url: str) -> str:
    """http://127.0.0.1:8801 → 127.0.0.1:8801（ConnectionConfig.domain 形态）。"""
    from urllib.parse import urlsplit  # noqa: PLC0415 —— 局部引用避免模块头杂讯

    return urlsplit(base_url).netloc or base_url


# ---- 产物行登记（tools 层持久化——save_snapshot 先例：图节点纯函数铁律不破，
#       工具自身携带 IO、session 短事务例外自管 commit，铁律 10 同 TurnRunner 口径）----


def _default_session_factory() -> Any:
    """生产会话构造（save_snapshot._default_session_factory 同构：懒导入——工具模块
    导入期不触 db 引擎单例；返回 AsyncSession 实例供 `async with` 直用）。"""
    from app.db.session import get_session_factory  # noqa: PLC0415 —— 同上懒导入口径

    return get_session_factory()()


async def register_code_artifacts(
    session_factory: Callable[[], Any] | None = None,
    *,
    user_id: str,
    thread_id: str,
    turn_id: str,
    artifacts: list[Any],
    artifact_type: str = "code_output",
) -> list[dict[str, str]]:
    """产物行落 artifacts 表（data-model §1.9——零迁移：artifact_type varchar(16)
    已容纳；filename 展示形态 artifacts/{basename} 沿 §5.2 冻结例前缀；rel_path 按
    OQ-7 threads/{tid}/artifacts/ 口径轮次子目录细化）。

    ``artifact_type`` 关键字参数（M7 批次 2 单元③，REQ-075）：缺省 ``code_output``
    ——既有调用（deep_code_exec 节点）零变更；file_gen 节点传 ``file_gen`` 落
    轮级生成文件行（filename=最终 CJK 名裸形态、content_type=类型注册表标准值，
    形态由调用方收集层定，本函数原样透传）。

    工具面持久化先例（save_snapshot）：session_factory 可注入（单测假体），缺省
    惰性生产工厂；自管 commit（短事务例外）。失败上抛由调用方（deep_code_exec
    节点）捕获转 errors[] 留痕——不阻断报告（REQ-023）。
    """
    from app.db.models import Artifact  # noqa: PLC0415 —— 懒导入（同口径）

    factory = session_factory or _default_session_factory
    registered: list[dict[str, str]] = []
    async with factory() as session:
        for artifact in artifacts:
            row = Artifact(
                id=uuid_module.uuid4(),
                user_id=uuid_module.UUID(user_id),
                thread_id=uuid_module.UUID(thread_id),
                turn_id=uuid_module.UUID(turn_id),
                artifact_type=artifact_type,
                filename=artifact.filename,
                rel_path=artifact.rel_path,
                size_bytes=int(artifact.size_bytes),
                content_type=artifact.content_type,
            )
            session.add(row)
            registered.append(
                {
                    "artifact_id": str(row.id),
                    "filename": artifact.filename,
                    "rel_path": artifact.rel_path,
                    "size_bytes": str(artifact.size_bytes),
                    "content_type": artifact.content_type,
                }
            )
        await session.commit()
    return registered
