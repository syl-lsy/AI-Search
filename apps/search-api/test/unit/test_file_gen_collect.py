"""unit：file_gen 收集层（app/agent/tools/file_gen_collect.py，M7 批次 2 单元②）。

契约锚点：
- api.md v1.64 §5.3（OQ-68/74 钉注）：file_gen 落库前魔数嗅探（`%PDF-`；`PK`+`word/`；
  `PK`+`xl/workbook`）与 content_type 一致性校验、不一致不登记（子因 type_not_allowed）；
  文件名规则=允许 CJK、去路径分隔符（/、\\）与控制字符、禁 `..`、≤80 字符；
  **收集层扩展名白名单为必设**（既有收割校验不拦后缀——批次 0 探针 §七 .exe 实证）；
- api.md v1.64 §7.4：file_gen_failed 封闭子因七值；有效白名单=三源相交
  （allowed_types 热更 ∩ 类型注册表代码常量 ∩ guide_{kind} 键在位），任缺即
  type_not_allowed，fail-closed；
- nacos-config.md v1.72 §3 file_gen 节：max_files 超限不登记、**子因 oversize**；
  max_file_mb 有效域 1~8；
- ARCHITECTURE v1.116 ADR-024：类型注册表=代码常量（扩展名→标准 content_type+魔数
  规则），不进 Nacos（魔数规则进运行时文本=安全面不可接受，否决条）；
- data-model.md §1.9 v1.42（迁移 0025/OQ-70）：xlsx/docx 标准 MIME 名 71 字符，
  content_type varchar(120) 容纳。

范式：沿 test_code_exec.py（假体 + _tmp_artifacts_dir；真文件真改名落 tmp_path——
本机 FS 单测零网络零沙箱零 DB）。
"""

import io
import re
import zipfile
from pathlib import Path
from typing import Any

import pytest

from app.agent.tools import code_exec, file_gen_collect
from app.core.config import sandbox_settings

THREAD_ID = "7d2f0a1e-1111-2222-3333-444455556666"
TURN_ID = "c31b9d74-abcd-0000-1111-222233334444"
_TURN8 = TURN_ID[:8]

_PDF_BYTES = b"%PDF-1.4\n%fake-probe\n"
_EXE_BYTES = b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00"


def _zip_bytes(entries: list[str]) -> bytes:
    """构造真 ZIP 容器（docx/xlsx 嗅探载体——namelist 入口形态即判定面）。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name in entries:
            zf.writestr(name, b"stub")
    return buffer.getvalue()


_DOCX_BYTES = _zip_bytes(["[Content_Types].xml", "word/document.xml"])
_XLSX_BYTES = _zip_bytes(["[Content_Types].xml", "xl/workbook.xml"])


@pytest.fixture
def _tmp_artifacts_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """沙箱产物目录隔离（test_code_exec.py:45 同款）——真改名不污染 ./data/sandbox。"""
    target = tmp_path / "sandbox"
    monkeypatch.setattr(sandbox_settings, "artifacts_dir", str(target))
    return target


def _seed_harvested(
    base: Path,
    *,
    ascii_name: str,
    data: bytes,
) -> Any:
    """播种一条收割产物（_harvest 产出形态：ASCII 临时名已按
    sanitize_artifact_basename 落盘——code_exec.py:568-573 等价物）。"""
    rel_path = code_exec.artifact_rel_path(THREAD_ID, TURN_ID, ascii_name)
    host = base / rel_path
    host.parent.mkdir(parents=True, exist_ok=True)
    host.write_bytes(data)
    return code_exec.CollectedArtifact(
        filename=code_exec.artifact_display_name(ascii_name),
        rel_path=rel_path,
        sandbox_path=f"/root/workspace/out/{ascii_name}",
        size_bytes=len(data),
        content_type=code_exec.guess_content_type(ascii_name),
    )


def _collect(
    base: Path,
    harvested: list[Any],
    *,
    allowed_types: list[str] | None = None,
    guide_ready_kinds: set[str] | None = None,
    summary: str = "周报",
    max_files: int = 3,
    max_file_mb: int = 8,
):
    return file_gen_collect.collect_file_gen_artifacts(
        harvested,
        allowed_types=allowed_types if allowed_types is not None else ["pdf", "docx", "xlsx"],
        guide_ready_kinds=guide_ready_kinds
        if guide_ready_kinds is not None
        else {"pdf", "docx", "xlsx"},
        summary=summary,
        thread_id=THREAD_ID,
        turn_id=TURN_ID,
        max_files=max_files,
        max_file_mb=max_file_mb,
    )


# ---- 注册表（代码常量面——ADR-024：扩展名→标准 content_type+魔数规则）----


def test_registry_covers_seed_types_with_standard_mime() -> None:
    """一期 seed 三类型在册；MIME 为标准类型名（OQ-70：docx=71、xlsx=65——均超
    varchar(64)，0025 宽化的修订动因；契约文本「71 字符」对 docx 精确、xlsx 为
    示意值，本断言钉实测长度）。"""
    assert set(file_gen_collect.FILE_GEN_TYPE_REGISTRY) == {"pdf", "docx", "xlsx"}
    spec = file_gen_collect.FILE_GEN_TYPE_REGISTRY["xlsx"]
    assert spec.extension == ".xlsx"
    assert (
        spec.content_type
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert len(spec.content_type) == 65  # > 64（OQ-70 动因事实）且 ≤ 120（0025 后列宽）
    docx = file_gen_collect.FILE_GEN_TYPE_REGISTRY["docx"]
    assert (
        docx.content_type
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert len(docx.content_type) == 71  # > 64 且 ≤ 120
    pdf = file_gen_collect.FILE_GEN_TYPE_REGISTRY["pdf"]
    assert pdf.extension == ".pdf" and pdf.content_type == "application/pdf"


# ---- 正链：白名单 + 魔数 + 改名 ----


def test_accepts_valid_pdf_renames_to_summary_timestamp(_tmp_artifacts_dir: Path) -> None:
    """真 PDF 过三源白名单与魔数 → 改名为 {summary}_{yyyyMMdd-HHmmss}.{ext}：
    物理文件移位、ASCII 临时名消失、rel_path 沿 artifact_rel_path 约定、content_type
    取注册表标准值（非收割期 guess 值）。"""
    harvested = [_seed_harvested(_tmp_artifacts_dir, ascii_name="report_draft.pdf", data=_PDF_BYTES)]

    accepted, violations = _collect(_tmp_artifacts_dir, harvested, summary="方案对比表")

    assert violations == []
    assert len(accepted) == 1
    item = accepted[0]
    assert re.fullmatch(r"方案对比表_\d{8}-\d{6}\.pdf", item.filename)
    assert item.rel_path == (
        f"threads/{THREAD_ID}/artifacts/turn{_TURN8}/{item.filename}"
    )
    assert item.content_type == "application/pdf"
    assert item.size_bytes == len(_PDF_BYTES)
    # 物理改名：新路径在、旧 ASCII 路径亡、字节保真
    new_host = Path(sandbox_settings.artifacts_dir) / item.rel_path
    old_host = Path(sandbox_settings.artifacts_dir) / harvested[0].rel_path
    assert new_host.exists() and not old_host.exists()
    assert new_host.read_bytes() == _PDF_BYTES


def test_mixed_multi_file_all_pass_with_per_type_mime(_tmp_artifacts_dir: Path) -> None:
    """混合三类型单轮全过（允许混合类型，REQ-075/OQ-56）——逐条 content_type 取
    注册表标准 MIME；文件名互不冲突。"""
    harvested = [
        _seed_harvested(_tmp_artifacts_dir, ascii_name="a.pdf", data=_PDF_BYTES),
        _seed_harvested(_tmp_artifacts_dir, ascii_name="b.docx", data=_DOCX_BYTES),
        _seed_harvested(_tmp_artifacts_dir, ascii_name="c.xlsx", data=_XLSX_BYTES),
    ]

    accepted, violations = _collect(_tmp_artifacts_dir, harvested, summary="调研交付")

    assert violations == []
    assert {item.content_type for item in accepted} == {
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }
    assert len({item.filename for item in accepted}) == 3  # 同轮同名碰撞由序号防重


# ---- 三源白名单（fail-closed，任缺一即 type_not_allowed）----


def test_extension_not_in_registry_rejected(_tmp_artifacts_dir: Path) -> None:
    """扩展名不在注册表（.exe——批次 0 探针 §七 实证收割不拦后缀的缺口）→
    type_not_allowed，不登记。"""
    harvested = [_seed_harvested(_tmp_artifacts_dir, ascii_name="payload.exe", data=_EXE_BYTES)]

    accepted, violations = _collect(_tmp_artifacts_dir, harvested)

    assert accepted == []
    assert [v.kind for v in violations] == ["type_not_allowed"]
    assert "payload.exe" in violations[0].source


def test_missing_from_allowed_types_rejected(_tmp_artifacts_dir: Path) -> None:
    """三源缺 allowed_types（热更面）→ type_not_allowed。"""
    harvested = [_seed_harvested(_tmp_artifacts_dir, ascii_name="a.pdf", data=_PDF_BYTES)]

    accepted, violations = _collect(
        _tmp_artifacts_dir, harvested, allowed_types=["docx", "xlsx"]
    )

    assert accepted == []
    assert [v.kind for v in violations] == ["type_not_allowed"]


def test_missing_guide_key_rejected(_tmp_artifacts_dir: Path) -> None:
    """三源缺 guide_{kind} 指引键 → type_not_allowed（nacos-config §3：
    缺某类型键=该类型回落禁用）。"""
    harvested = [_seed_harvested(_tmp_artifacts_dir, ascii_name="a.pdf", data=_PDF_BYTES)]

    accepted, violations = _collect(
        _tmp_artifacts_dir, harvested, guide_ready_kinds={"docx", "xlsx"}
    )

    assert accepted == []
    assert [v.kind for v in violations] == ["type_not_allowed"]


# ---- 魔数嗅探（伪冒改名→type_not_allowed）----


def test_exe_renamed_to_pdf_detected_by_magic(_tmp_artifacts_dir: Path) -> None:
    """.exe 内容改名 .pdf：三源白名单全过、魔数嗅探拒收（§5.3「魔数与扩展名一致」）。

    note：本形态=「扩展名与注册表一致但字节头不是 %PDF-」——伪冒判定的核心断言面。"""
    harvested = [_seed_harvested(_tmp_artifacts_dir, ascii_name="report.pdf", data=_EXE_BYTES)]

    accepted, violations = _collect(_tmp_artifacts_dir, harvested, summary="伪装件")

    assert accepted == []
    assert [v.kind for v in violations] == ["type_not_allowed"]


def test_zip_without_word_entry_renamed_docx_rejected(_tmp_artifacts_dir: Path) -> None:
    """ZIP 容器但 namelist 无 word/ 入口 → 非 DOCX → type_not_allowed。"""
    bogus = _zip_bytes(["[Content_Types].xml", "xl/workbook.xml"])  # 实为 xlsx 形态
    harvested = [_seed_harvested(_tmp_artifacts_dir, ascii_name="fake.docx", data=bogus)]

    accepted, violations = _collect(_tmp_artifacts_dir, harvested)

    assert accepted == []
    assert [v.kind for v in violations] == ["type_not_allowed"]


def test_docx_and_xlsx_zip_containers_accepted(_tmp_artifacts_dir: Path) -> None:
    """真 ZIP 容器（PK 头 + word/ / xl/ 入口）过嗅探——§5.3 `PK`+`word/` /
    `PK`+`xl/workbook` 两形。"""
    harvested = [
        _seed_harvested(_tmp_artifacts_dir, ascii_name="r.docx", data=_DOCX_BYTES),
        _seed_harvested(_tmp_artifacts_dir, ascii_name="r2.xlsx", data=_XLSX_BYTES),
    ]

    accepted, violations = _collect(_tmp_artifacts_dir, harvested, summary="报表")

    assert violations == []
    assert len(accepted) == 2


# ---- 上限（单文件 max_file_mb→oversize；max_files 超限不登记、子因 oversize）----


def test_single_file_over_max_file_mb_is_oversize(_tmp_artifacts_dir: Path) -> None:
    harvested = [
        _seed_harvested(_tmp_artifacts_dir, ascii_name="big.pdf", data=_PDF_BYTES)
    ]
    # size 元数据超限（造一个声明 9MB 的条目——物理字节不放大，门控在元数据面）
    oversized = code_exec.CollectedArtifact(
        filename=harvested[0].filename,
        rel_path=harvested[0].rel_path,
        sandbox_path=harvested[0].sandbox_path,
        size_bytes=9 * 1024 * 1024,
        content_type=harvested[0].content_type,
    )

    accepted, violations = _collect(_tmp_artifacts_dir, [oversized], max_file_mb=8)

    assert accepted == []
    assert [v.kind for v in violations] == ["oversize"]


def test_files_over_max_files_not_registered(_tmp_artifacts_dir: Path) -> None:
    """超过 max_files 的多余文件不登记留痕，子因 oversize（nacos-config §3：
    「max_files 热更即生效（超限不登记，子因 oversize）」）。"""
    harvested = [
        _seed_harvested(_tmp_artifacts_dir, ascii_name=f"f{i}.pdf", data=_PDF_BYTES)
        for i in range(3)
    ]

    accepted, violations = _collect(_tmp_artifacts_dir, harvested, max_files=2)

    assert len(accepted) == 2
    assert [v.kind for v in violations] == ["oversize"]
    assert "f2.pdf" in violations[0].source


# ---- 命名净化（OQ-68：去路径分隔符与控制字符、禁 ..、≤80、CJK 允许）----


def test_cjk_summary_sanitized_of_separators_control_and_dotdot(
    _tmp_artifacts_dir: Path,
) -> None:
    harvested = [_seed_harvested(_tmp_artifacts_dir, ascii_name="a.pdf", data=_PDF_BYTES)]

    accepted, violations = _collect(
        _tmp_artifacts_dir, harvested, summary="a/b\\c..\x07周报 报告"
    )

    assert violations == []
    name = accepted[0].filename
    assert "/" not in name and "\\" not in name
    assert ".." not in name
    assert "\x07" not in name
    assert "周报" in name  # CJK 保留
    assert len(name) <= 80
    assert name.endswith(".pdf")


def test_final_name_capped_at_80_chars(_tmp_artifacts_dir: Path) -> None:
    """超长 summary → 最终文件名 ≤80（OQ-68 落库文件名硬上限，截主干保扩展名）。"""
    harvested = [_seed_harvested(_tmp_artifacts_dir, ascii_name="a.pdf", data=_PDF_BYTES)]

    accepted, _ = _collect(_tmp_artifacts_dir, harvested, summary="长" * 300)

    name = accepted[0].filename
    assert len(name) <= 80
    assert name.endswith(".pdf")


def test_blank_summary_falls_back_to_stem(_tmp_artifacts_dir: Path) -> None:
    """summary 净化后为空 → 回落固定主干（不产空名/裸扩展名文件）。"""
    harvested = [_seed_harvested(_tmp_artifacts_dir, ascii_name="a.pdf", data=_PDF_BYTES)]

    accepted, violations = _collect(_tmp_artifacts_dir, harvested, summary=" / \\ .. \x07 ")

    assert violations == []
    assert re.fullmatch(r"file_\d{8}-\d{6}\.pdf", accepted[0].filename)


def test_same_round_name_collision_gets_sequence_suffix(_tmp_artifacts_dir: Path) -> None:
    """同轮同 summary 两文件（同秒时间戳必撞名）→ 序号防覆盖，两物理文件共存。"""
    harvested = [
        _seed_harvested(_tmp_artifacts_dir, ascii_name="f1.pdf", data=_PDF_BYTES),
        _seed_harvested(_tmp_artifacts_dir, ascii_name="f2.pdf", data=_PDF_BYTES),
    ]

    accepted, violations = _collect(_tmp_artifacts_dir, harvested, summary="周报")

    assert violations == []
    assert len({item.filename for item in accepted}) == 2
    assert any("-2_" in item.filename for item in accepted)
    for item in accepted:
        assert (Path(sandbox_settings.artifacts_dir) / item.rel_path).exists()


def test_long_summary_collision_sequence_survives_truncation(
    _tmp_artifacts_dir: Path,
) -> None:
    """评审修复轮 P1-1：长 summary（净化后 ≥ 预算）下序号后缀不得被总长截断吃掉。

    修前形态：先拼「-{n}」再截主干 → seq≥2 候选名与 seq=1 完全同名 →
    `_unique_final_name` 存在性检查永不通过 → 节点内同步死循环（卡死事件循环，
    asyncio.timeout 无法抢占）。修后：序号预算预留，候选名随 sequence 严格可区分，
    多文件同秒收集恒终止且各名 ≤80。"""
    harvested = [
        _seed_harvested(_tmp_artifacts_dir, ascii_name=f"long{i}.pdf", data=_PDF_BYTES)
        for i in range(3)
    ]

    accepted, violations = _collect(
        _tmp_artifacts_dir, harvested, summary="长" * 300  # 远超预算（xlsx=59/pdf=60 字符）
    )

    assert violations == []
    names = [item.filename for item in accepted]
    assert len(set(names)) == 3  # 修前 seq1==seq2==seq3 → 收集死循环，此断言不可达
    assert any("-2_" in name for name in names)
    assert any("-3_" in name for name in names)
    for name in names:
        assert len(name) <= 80
        assert name.endswith(".pdf")


def test_long_summary_sequence_names_distinct_at_pure_function_level() -> None:
    """无环探针（修前红证据形态）：直接断言同 now 下 seq1/seq2/seq3 候选名互异——
    修前三者完全同名（序号段被 budget 截掉），本断言即红。"""
    from datetime import UTC, datetime

    fixed = datetime(2026, 12, 23, 12, 0, 0, tzinfo=UTC)
    names = [
        file_gen_collect.build_file_gen_filename(
            "长" * 300, ".pdf", now=fixed, sequence=seq
        )
        for seq in (1, 2, 3)
    ]
    assert len(set(names)) == 3
    assert names[1].endswith("-2_20261223-120000.pdf")
    assert names[2].endswith("-3_20261223-120000.pdf")
    assert all(len(name) <= 80 for name in names)


# ---- 防御分支（收割登记文件物理缺失——不可达面，防御性映射）----


def test_missing_physical_file_defensive_branch(_tmp_artifacts_dir: Path) -> None:
    """收割条目指向的宿主文件缺失（不可达防御面）→ 不登记 + 留痕，整轮统一成败由
    节点侧按 violations 非空收口。"""
    ghost = code_exec.CollectedArtifact(
        filename="artifacts/ghost.pdf",
        rel_path=code_exec.artifact_rel_path(THREAD_ID, TURN_ID, "ghost.pdf"),
        sandbox_path="/root/workspace/out/ghost.pdf",
        size_bytes=10,
        content_type="application/pdf",
    )

    accepted, violations = _collect(_tmp_artifacts_dir, [ghost], summary="幽灵")

    assert accepted == []
    assert [v.kind for v in violations] == ["no_output"]
    assert "ghost.pdf" in violations[0].source


def test_empty_harvest_yields_zero_accepted_zero_violations(_tmp_artifacts_dir: Path) -> None:
    """空收割 → (空, 空)——no_output 子因由节点侧按「双空」推导（收集层不越权判定）。"""
    accepted, violations = _collect(_tmp_artifacts_dir, [])

    assert accepted == [] and violations == []
