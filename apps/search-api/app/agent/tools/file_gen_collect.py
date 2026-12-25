"""file_gen 收集层（M7 批次 2 单元②——REQ-075；ADR-024 类型通用通道）。

职责边界（plan `.zcode/plans/plan-m7-filegen-20261223.md` 批次 2 第 2 条）：收割
之后、产物行登记之前的纯判定/改名层——①三源有效白名单（fail-closed）②魔数嗅探
③上限门控 ④两段式 CJK 命名（ASCII 临时名 → 最终名物理改名）。**零 SSE 信号、
零 DB、零日志**——violations 列表交调用方（file_gen 节点，单元④/⑥）转
errors[] 诊断与 stage(file_gen,failed) 固定话术；本模块可全量确定性单测。

契约锚点：
- api.md v1.64 §5.3（OQ-68/74）：落库前魔数嗅探（``%PDF-`` / ``PK``+``word/`` /
  ``PK``+``xl/workbook``）与声明 content_type 一致性校验，不一致不登记（子因
  ``type_not_allowed``）；**收集层扩展名白名单为必设**——既有收割校验不拦后缀
  （批次 0 探针 §七 ``.exe`` 实证），须独立校验「扩展名 ∈ 有效白名单 ∧ 魔数与
  扩展名一致」；文件名规则=允许 CJK、去路径分隔符（``/`` ``\\``）与控制字符、
  禁 ``..``、≤80 字符；
- api.md v1.64 §7.4：file_gen_failed 封闭子因七值（sandbox_unavailable |
  exec_timeout | script_error | no_output | oversize | type_not_allowed |
  register_error）——本层产出仅涉 ``type_not_allowed``/``oversize`` 两种（+
  防御分支 no_output，见 FileGenViolation docstring）；多文件统一成败（OQ-60：
  任一文件失败=整轮失败零产物行）由调用方按「violations 非空即失败」收口；
- nacos-config.md v1.72 §3 file_gen 节：**max_files 超限不登记、子因 oversize**；
  max_file_mb 有效域 1~8（validator 软校验，本层不重复校验值域）；
- ARCHITECTURE v1.116 ADR-024：类型注册表=**代码常量**（扩展名→标准 content_type
  +魔数规则），不进 Nacos（魔数规则进运行时文本=安全面不可接受，ADR 否决条）；
  有效白名单=``allowed_types``（热更）∩ 注册表 ∩ ``guide_{kind}`` 键——任缺即
  不可用，fail-closed；
- data-model.md §1.9 v1.42（迁移 0025/OQ-70）：xlsx/docx 标准 MIME 名 71 字符
  >64——本模块注册的标准类型名是 content_type varchar(120) 的消费动因。

两段式命名（§5.3 v1.64 钉注）：沙箱内落盘沿用 ASCII 临时名（既有收割 basename
白名单不改，``sanitize_artifact_basename``）；本层复制位改名（os.replace 同目录
原子改名）为 ``{净化 summary}_{yyyyMMdd-HHmmss}.{ext}`` 最终 CJK 名；同线程同轮
撞名（同秒时间戳+同 summary）加序号防覆盖。
"""

import io
import re
import zipfile
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.agent.tools.code_exec import CollectedArtifact, artifact_rel_path
from app.core.config import sandbox_settings

__all__ = [
    "FILE_GEN_FILENAME_MAX_CHARS",
    "FILE_GEN_TYPE_REGISTRY",
    "FileGenTypeSpec",
    "FileGenViolation",
    "build_file_gen_filename",
    "collect_file_gen_artifacts",
    "sanitize_file_gen_summary",
]

# ---- 类型注册表（代码常量——ADR-024：扩展名→标准 content_type+魔数规则）----


@dataclass(frozen=True)
class FileGenTypeSpec:
    """单类型注册条目：扩展名、标准 MIME（登记行 content_type）、魔数校验规则。"""

    kind: str
    extension: str  # 含点、小写（.pdf/.docx/.xlsx）
    content_type: str  # 登记标准类型名（不用短别名，OQ-70）
    verify_magic: Callable[[bytes], bool]  # 字节头 → 与声明类型一致？


def _magic_is_pdf(data: bytes) -> bool:
    """PDF 魔数：文件头 ``%PDF-``（api.md §5.3 嗅探形一；PDF 头签名 5 字节）。"""
    return data.startswith(b"%PDF-")


def _magic_is_zip_with_entry(prefix: str) -> Callable[[bytes], bool]:
    """Office Open XML 魔数工厂：ZIP 容器（PK 头）∧ namelist 入口含指定前缀。

    §5.3 嗅探形二/三：``PK``+``word/``（docx）/ ``PK``+``xl/workbook``（xlsx——
    ``xl/`` 前缀即覆盖 workbook.xml 等标准入口）。
    """

    def _verify(data: bytes) -> bool:
        if not data.startswith(b"PK\x03\x04"):
            return False
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                return any(name.startswith(prefix) for name in archive.namelist())
        except (zipfile.BadZipFile, OSError, EOFError):
            return False  # 损坏容器/截断文件——与声明类型不一致

    return _verify


#: 一期 seed 三类型（PRD v1.59 OQ-74：仅一期举例非封闭清单——新类型接入=
#: 白名单热更 + 指引键 + 此处一行注册表代码 + 前端图标映射，ADR-024 三步）
FILE_GEN_TYPE_REGISTRY: dict[str, FileGenTypeSpec] = {
    "pdf": FileGenTypeSpec(
        kind="pdf",
        extension=".pdf",
        content_type="application/pdf",
        verify_magic=_magic_is_pdf,
    ),
    "docx": FileGenTypeSpec(
        kind="docx",
        extension=".docx",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        verify_magic=_magic_is_zip_with_entry("word/"),
    ),
    "xlsx": FileGenTypeSpec(
        kind="xlsx",
        extension=".xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        verify_magic=_magic_is_zip_with_entry("xl/"),
    ),
}

# ---- 命名净化（OQ-68：去路径分隔符与控制字符、禁 ..、最终名 ≤80、CJK 允许）----

#: 落库文件名硬上限（api.md §5.3 v1.64：≤80 字符——含 summary/时间戳/扩展名全长）
FILE_GEN_FILENAME_MAX_CHARS: int = 80

#: 时间戳段（PRD REQ-075/OQ-56：``{内容简述}_{yyyyMMdd-HHmmss}.{ext}``——秒精度）
_TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"

#: 路径分隔符（/ \\）与控制字符（Cc 区 + DEL）——替换为 _
_SUMMARY_UNSAFE_RE = re.compile(r"[\\/\x00-\x1f\x7f]")

#: 连续下划线折叠（分隔符/控制字符/`..` 替换产生的 ``_`` 串收敛为单个）
_SUMMARY_RUN_RE = re.compile(r"_+")

#: summary 净化后为空的回落主干（bare 名/裸扩展名不可产）
_FALLBACK_SUMMARY_STEM = "file"


def sanitize_file_gen_summary(raw: str) -> str:
    """summary 净化：路径分隔符与控制字符替换 ``_``、``..`` 禁用（替换 ``_``）、
    连续 ``_`` 折叠、剥首尾空白/点/下划线。CJK 原样保留（OQ-68）。"""
    cleaned = _SUMMARY_UNSAFE_RE.sub("_", raw).replace("..", "_")
    cleaned = _SUMMARY_RUN_RE.sub("_", cleaned)
    return cleaned.strip(" ._")


def build_file_gen_filename(
    summary: str,
    extension: str,
    *,
    now: datetime | None = None,
    sequence: int = 1,
) -> str:
    """``{净化 summary}_{yyyyMMdd-HHmmss}{-序号?}.{ext}``，总长 ≤80（OQ-68——
    截主干保时间戳与扩展名；净化后为空回落固定主干）。sequence>1 为同轮撞名序号。

    序号后缀预算（评审修复轮 P1-1）：**先**按总长预算截断基础主干、**再**拼
    ``-{n}`` 后缀——长 summary（净化后 ≥ 预算）下若先拼后截，序号段会被截掉，
    seq≥2 候选名与 seq=1 完全同名 → `_unique_final_name` 存在性检查永不通过
    （节点内同步死循环，卡死事件循环）。预留后缀预算后主干至少保留 1 字符且
    序号段恒在，候选名随 sequence 严格单调可区分。"""
    timestamp = (now or datetime.now(UTC)).strftime(_TIMESTAMP_FORMAT)
    budget = FILE_GEN_FILENAME_MAX_CHARS - len(timestamp) - 1 - len(extension)
    stem = sanitize_file_gen_summary(summary)
    if not stem:
        stem = _FALLBACK_SUMMARY_STEM
    if sequence > 1:
        suffix = f"-{sequence}"
        stem = stem[: max(1, budget - len(suffix))] + suffix
    else:
        stem = stem[: max(1, budget)]
    return f"{stem}_{timestamp}{extension}"


# ---- 违规条目（七值子因映射——调用方转 errors[] 诊断条）----


@dataclass(frozen=True)
class FileGenViolation:
    """单文件违规留痕（api.md §7.4 file_gen_failed 子因 + 诊断 detail 素材）。

    kind 取值（本层可产）：``type_not_allowed``（扩展名/白名单/魔数任一不符）、
    ``oversize``（单文件超 max_file_mb 或超 max_files——nacos-config §3：超限不
    登记、子因 oversize）、``no_output``（**防御分支**：收割条目指向的宿主文件
    缺失——_harvest 写后即收的正常链路不可达，防御性映射为「无产物可交付」；
    detail 保留缺失真因供诊断，与「脚本零产物」的 no_output 语义在调用方收口面
    等价〔统一成败〕）。零用户回显义务——节点侧 detail 用固定类别话术。
    """

    kind: str
    source: str  # 触发文件标识（收割 basename；诊断定位面，不出用户可见通道）
    detail: str  # 内部原因（零敏感回显义务；日志/诊断消费）


# ---- 收集主入口 ----


def collect_file_gen_artifacts(
    harvested: Sequence[Any],
    *,
    allowed_types: Collection[str],
    guide_ready_kinds: Collection[str],
    summary: str,
    thread_id: str,
    turn_id: str,
    max_files: int,
    max_file_mb: int,
) -> tuple[list[CollectedArtifact], list[FileGenViolation]]:
    """收割条目 → 有效白名单/魔数/上限三重门控 → 改名登记形态。

    参数：
    - ``harvested``：``code_exec._harvest`` 产出（CollectedArtifact 序列——ASCII
      临时名已落盘宿主 ``{artifacts_dir}/{rel_path}``，code_exec.py:568-573）；
    - ``allowed_types``：Nacos ``file_gen.allowed_types`` 热更值（validator 已归一
      小写；此处防御性再归一）；``guide_ready_kinds``：``file_gen.guide_{kind}``
      键在位集合（节点入口装配期判定）；``summary``：命名摘要（节点传入，本轮
      正文派生）；
    - ``max_files``/``max_file_mb``：nacos-config §3 file_gen 节热更值。

    返回 ``(accepted, violations)``：
    - accepted=可登记条目（CollectedArtifact，filename=最终 CJK 名〔§7.4 done
      例裸名形态，无 artifacts/ 前缀〕、rel_path 沿 artifact_rel_path 约定、
      content_type=注册表标准 MIME）——调用方交 register_code_artifacts（单元③
      参数化 artifact_type="file_gen"）落库；
    - violations 非空 ⇒ 调用方按统一成败（OQ-60）收口整轮失败，零产物行；
      accepted 与 violations 双空 ⇒ ``no_output``（脚本零产物，调用方推导）。

    判定序：扩展名→注册表→三源白名单（零 IO 先行）→ 单文件上限（元数据）→
    轮内数量上限 → 魔数嗅探（读字节，最后执行）→ 物理改名。物理改名仅发生在
    全部门控通过后——违规文件的收割临时名保持原位（统一成败后由节点 best-effort
    清理，api.md §7.4 register_error 段同口径）。
    """
    allowed = {str(item).strip().lower() for item in allowed_types}
    guides = {str(item).strip().lower() for item in guide_ready_kinds}
    base = Path(sandbox_settings.artifacts_dir)

    accepted: list[CollectedArtifact] = []
    violations: list[FileGenViolation] = []
    for item in harvested:
        basename = str(getattr(item, "rel_path", "")).rsplit("/", 1)[-1]
        extension = Path(basename).suffix.lower()
        spec = next(
            (s for s in FILE_GEN_TYPE_REGISTRY.values() if s.extension == extension),
            None,
        )
        if spec is None:
            violations.append(
                FileGenViolation(
                    kind="type_not_allowed",
                    source=basename,
                    detail=f"扩展名不在类型注册表：{extension or '<无>'}",
                )
            )
            continue
        if spec.kind not in allowed or spec.kind not in guides:
            violations.append(
                FileGenViolation(
                    kind="type_not_allowed",
                    source=basename,
                    detail=(
                        f"三源白名单缺一（allowed={spec.kind in allowed}, "
                        f"guide={spec.kind in guides}）"
                    ),
                )
            )
            continue
        size_bytes = int(getattr(item, "size_bytes", 0) or 0)
        if size_bytes > max_file_mb * 1024 * 1024:
            violations.append(
                FileGenViolation(
                    kind="oversize",
                    source=basename,
                    detail=f"单文件超 max_file_mb={max_file_mb}（{size_bytes} 字节）",
                )
            )
            continue
        if len(accepted) >= max_files:
            violations.append(
                FileGenViolation(
                    kind="oversize",
                    source=basename,
                    detail=f"超出 max_files={max_files}（超限不登记）",
                )
            )
            continue

        source_host = base / str(item.rel_path)
        if not source_host.is_file():
            violations.append(
                FileGenViolation(
                    kind="no_output",
                    source=basename,
                    detail="收割登记文件物理缺失（防御分支）",
                )
            )
            continue
        data = source_host.read_bytes()
        if not spec.verify_magic(data):
            violations.append(
                FileGenViolation(
                    kind="type_not_allowed",
                    source=basename,
                    detail=f"魔数与声明类型 {spec.kind} 不一致",
                )
            )
            continue

        final_name = _unique_final_name(
            base=base,
            summary=summary,
            extension=spec.extension,
            thread_id=thread_id,
            turn_id=turn_id,
        )
        final_rel = artifact_rel_path(thread_id, turn_id, final_name)
        target_host = base / final_rel
        source_host.replace(target_host)  # 同目录原子改名（os.replace 语义）
        accepted.append(
            CollectedArtifact(
                filename=final_name,
                rel_path=final_rel,
                sandbox_path=str(getattr(item, "sandbox_path", "")),
                size_bytes=len(data),
                content_type=spec.content_type,
            )
        )
    return accepted, violations


def _unique_final_name(
    *,
    base: Path,
    summary: str,
    extension: str,
    thread_id: str,
    turn_id: str,
) -> str:
    """撞名序号推进：同轮同 summary（同秒时间戳必同名）→ ``-{n}`` 序号防覆盖。

    时间戳在循环外求值一次（评审修复轮 P1-1 顺带修：循环内 datetime.now 二次
    取值会跨秒漂移——seq=1 用第 N 秒、seq=2 用第 N+1 秒，同名判定面失真且产物
    文件名时间戳不一致）。序号后缀预算由 build_file_gen_filename 预留（长 summary
    下候选名随 sequence 严格可区分，循环恒终止）。"""
    sequence = 1
    now = datetime.now(UTC)
    while True:
        candidate = build_file_gen_filename(summary, extension, now=now, sequence=sequence)
        if not (base / artifact_rel_path(thread_id, turn_id, candidate)).exists():
            return candidate
        sequence += 1
