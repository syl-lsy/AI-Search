"""unit：KB 图片文本化（REQ-072/A58，KB 图片管线批 3——OCR→VLM 兜底）。

钉住的语义（方案 §3.F / 契约 nacos-config v1.63 `kb.image` 12 键 + prompts
`kb.image_caption`）：
- 分流判据 = OCR 有效字符数（去空白）< `ocr_min_chars`(30) 触发 VLM；
  OCR 足够 → 零 VLM 调用（成本面）；
- 两者都有 → caption = VLM 概述（≤caption_max_chars）+ OCR 文本
  （≤ocr_text_max_chars）；
- VLM 结构化输出 `{"image_class","caption"}` 严格校验（类别四值枚举、caption
  非空），结构非法重试 1 次后按失败；
- OCR 失败 → VLM 兜底 → VLM 也失败 = `text_status=failed`（不出 chunk）；
  OCR 空 + VLM 空 = `empty`（不出 chunk）；
- 类别集四值（图表/截图/照片/流程图）+「不确定归截图」兜底句进提示词。

全部 OCR/VLM 以注入假体直构（零网络零重模型）。
"""

import json
import re
from typing import Any

import pytest

from app.agent.prompts import (
    PromptRenderError,
    builtin_prompt_files,
    load_builtin_prompt,
    render_prompt,
)
from app.config_center.defaults import PROMPTS_CONFIG
from app.rag import image_text as it

_PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")


# ---------------------------------------------------------------------------
# 内置提示词注册与占位符面（批 1 契约锁死）
# ---------------------------------------------------------------------------


def test_builtin_prompt_registered() -> None:
    assert builtin_prompt_files()["kb.image_caption"] == "kb/image_caption.txt"


def test_builtin_prompt_placeholder_set_matches_contract_seed() -> None:
    """内置默认占位符集 == 契约种子占位符集（image_classes/query_lang/caption_max_chars）。"""
    builtin = load_builtin_prompt("kb.image_caption")
    seed = PROMPTS_CONFIG["prompts"]["kb.image_caption"]
    assert set(_PLACEHOLDER_RE.findall(builtin)) == set(_PLACEHOLDER_RE.findall(seed))
    assert set(_PLACEHOLDER_RE.findall(builtin)) == {
        "image_classes",
        "query_lang",
        "caption_max_chars",
    }


def test_image_classes_prompt_has_four_classes_and_fallback() -> None:
    """类别集四值 + 每类定义句 + 「不确定归截图」兜底句。"""
    text = it.image_classes_prompt()
    for name in ("图表", "截图", "照片", "流程图"):
        assert name in text
    assert "不确定" in text and "截图" in text


def test_rendered_prompt_contains_classes_and_limits() -> None:
    template = load_builtin_prompt("kb.image_caption")
    rendered = render_prompt(
        template,
        {
            "image_classes": it.image_classes_prompt(),
            "query_lang": "zh",
            "caption_max_chars": "500",
        },
    )
    assert "流程图" in rendered and "500" in rendered
    with pytest.raises(PromptRenderError):
        render_prompt(template, {"query_lang": "zh"})


# ---------------------------------------------------------------------------
# 纯函数：分流 / 拼接 / 结构化输出校验
# ---------------------------------------------------------------------------


def test_valid_char_count_ignores_whitespace() -> None:
    assert it.valid_char_count(" 你 好 \n 世界 ") == 4
    assert it.valid_char_count(None) == 0
    assert it.valid_char_count("   ") == 0


def test_should_use_vlm_boundary() -> None:
    assert it.should_use_vlm("字" * 29, ocr_min_chars=30) is True
    assert it.should_use_vlm("字" * 30, ocr_min_chars=30) is False
    assert it.should_use_vlm(None, ocr_min_chars=30) is True


def test_assemble_caption_caps_each_part() -> None:
    combined = it.assemble_caption(
        "V" * 700, "O" * 1500, caption_max_chars=500, ocr_text_max_chars=1000
    )
    vlm_part, ocr_part = combined.split("\n", 1)
    assert vlm_part == "V" * 500
    assert ocr_part == "O" * 1000


def test_assemble_caption_single_parts() -> None:
    assert it.assemble_caption("VLM", None, caption_max_chars=500, ocr_text_max_chars=1000) == "VLM"
    assert it.assemble_caption(None, "OCR", caption_max_chars=500, ocr_text_max_chars=1000) == "OCR"


@pytest.mark.parametrize(
    ("raw", "ok"),
    [
        (json.dumps({"image_class": "图表", "caption": "季度营收曲线"}, ensure_ascii=False), True),
        (json.dumps({"image_class": "截图", "caption": "界面"}, ensure_ascii=False), True),
        ("```json\n" + json.dumps({"image_class": "照片", "caption": "x"}, ensure_ascii=False) + "\n```", False),
        (json.dumps({"image_class": "其他", "caption": "x"}, ensure_ascii=False), False),
        (json.dumps({"image_class": "图表", "caption": "  "}, ensure_ascii=False), False),
        ("not json", False),
        (json.dumps({"caption": "x"}, ensure_ascii=False), False),
    ],
)
def test_parse_caption_payload_strict(raw: str, ok: bool) -> None:
    parsed = it.parse_caption_payload(raw)
    assert (parsed is not None) is ok


def test_parse_caption_truncates_class_string() -> None:
    parsed = it.parse_caption_payload(
        json.dumps({"image_class": "流程图", "caption": "流程"}, ensure_ascii=False)
    )
    assert parsed == ("流程图", "流程")


# ---------------------------------------------------------------------------
# 配置投影
# ---------------------------------------------------------------------------


def test_load_config_defaults_all_off() -> None:
    cfg = it.load_image_text_config({})
    assert cfg.text_enabled is False
    assert cfg.answer_enabled is False
    assert cfg.enabled is False
    assert cfg.vlm_fallback_enabled is True
    assert cfg.ocr_min_chars == 30
    assert cfg.caption_max_chars == 500
    assert cfg.ocr_text_max_chars == 1000
    assert cfg.vlm_timeout_s == 30
    assert cfg.vlm_max_tokens == 1024
    # OCR 引擎复用 kb.normalizer（不设第二套）
    assert cfg.ocr_engine == "paddleocr"


def test_load_config_reads_image_and_normalizer() -> None:
    spec = {
        "kb": {
            "image": {
                "text_enabled": True,
                "answer_enabled": True,
                "ocr_min_chars": 5,
                "caption_max_chars": 120,
                "ocr_text_max_chars": 200,
                "vlm_timeout_s": 9,
                "vlm_max_tokens": 512,
                "vlm_fallback_enabled": False,
            },
            "normalizer": {"ocr_enabled": False, "ocr_engine": "paddleocr"},
        },
        "vision": {"thinking": "low"},
    }
    cfg = it.load_image_text_config(spec)
    assert cfg.text_enabled is True and cfg.answer_enabled is True
    assert cfg.ocr_min_chars == 5 and cfg.caption_max_chars == 120
    assert cfg.ocr_text_max_chars == 200 and cfg.vlm_timeout_s == 9
    assert cfg.vlm_max_tokens == 512 and cfg.vlm_fallback_enabled is False
    assert cfg.ocr_enabled is False
    assert cfg.vision_thinking == "low"


# ---------------------------------------------------------------------------
# 文本化分流（注入假体）
# ---------------------------------------------------------------------------


class _Vlm:
    def __init__(self, outputs: list[str | BaseException]) -> None:
        self.outputs = list(outputs)
        self.calls = 0

    async def __call__(self) -> str:
        self.calls += 1
        out = self.outputs.pop(0) if self.outputs else RuntimeError("no output")
        if isinstance(out, BaseException):
            raise out
        return out


def _cfg(**image: Any) -> it.ImageTextConfig:
    return it.load_image_text_config({"kb": {"image": dict(image)}})


async def test_ocr_sufficient_skips_vlm() -> None:
    vlm = _Vlm([RuntimeError("must not be called")])
    result = await it.textualize_image(
        image_id="i1", ocr_text="字" * 40, vlm_call=vlm, config=_cfg()
    )
    assert vlm.calls == 0
    assert result.text_status == "done"
    assert result.text_source == "ocr"
    assert result.caption == "字" * 40


async def test_ocr_insufficient_vlm_success_combines() -> None:
    payload = json.dumps({"image_class": "图表", "caption": "营收曲线"}, ensure_ascii=False)
    vlm = _Vlm([payload])
    result = await it.textualize_image(
        image_id="i2", ocr_text="轴 2024", vlm_call=vlm, config=_cfg()
    )
    assert vlm.calls == 1
    assert result.text_status == "done"
    assert result.text_source == "ocr_vlm"
    assert result.caption == "营收曲线\n轴 2024"
    assert result.image_class == "图表"


async def test_ocr_failed_and_vlm_failed_is_failed() -> None:
    vlm = _Vlm([RuntimeError("vlm down"), RuntimeError("vlm down")])
    result = await it.textualize_image(
        image_id="i3", ocr_text=None, vlm_call=vlm, config=_cfg()
    )
    assert vlm.calls == 2  # 结构非法/异常重试 1 次（共 2 次）
    assert result.text_status == "failed"
    assert result.caption is None


async def test_ocr_empty_and_vlm_empty_is_empty() -> None:
    vlm = _Vlm(["", ""])
    result = await it.textualize_image(
        image_id="i4", ocr_text="", vlm_call=vlm, config=_cfg()
    )
    assert result.text_status == "empty"
    assert result.caption is None
    assert vlm.calls == 1  # 空输出即空态（非结构非法，不重试）


async def test_structured_invalid_retried_once_then_vlm_failed() -> None:
    vlm = _Vlm(["not json", "still not json"])
    result = await it.textualize_image(
        image_id="i5", ocr_text=None, vlm_call=vlm, config=_cfg()
    )
    assert vlm.calls == 2
    assert result.text_status == "failed"


async def test_partial_ocr_survives_vlm_failure_as_ocr() -> None:
    """OCR 不足但有文本、VLM 两连败 → 仍产 OCR 文本（不上调失败）。"""
    vlm = _Vlm([RuntimeError("down"), RuntimeError("down")])
    result = await it.textualize_image(
        image_id="i6", ocr_text="少量文字", vlm_call=vlm, config=_cfg()
    )
    assert result.text_status == "done"
    assert result.text_source == "ocr"
    assert result.caption == "少量文字"


async def test_vlm_fallback_disabled_uses_ocr_only() -> None:
    vlm = _Vlm([RuntimeError("must not be called")])
    result = await it.textualize_image(
        image_id="i7",
        ocr_text="少量文字",
        vlm_call=vlm,
        config=_cfg(vlm_fallback_enabled=False),
    )
    assert vlm.calls == 0
    assert result.text_status == "done"
    assert result.text_source == "ocr"


async def test_vlm_fallback_disabled_empty_ocr_is_empty() -> None:
    result = await it.textualize_image(
        image_id="i8",
        ocr_text="",
        vlm_call=_Vlm([]),
        config=_cfg(vlm_fallback_enabled=False),
    )
    assert result.text_status == "empty"


# ---------------------------------------------------------------------------
# caption chunk 发射（阶段层：text_enabled 门 + 写回原料）
# ---------------------------------------------------------------------------


class _FakeImageRepo:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = list(rows)
        self.listed: list[str] = []
        self.applied: list[tuple[str, list[Any]]] = []

    async def list_stored_images(self, doc_id: str) -> list[dict[str, Any]]:
        self.listed.append(doc_id)
        return list(self.rows)

    async def apply_text_results(self, doc_id: str, results: list[Any]) -> None:
        self.applied.append((doc_id, list(results)))


class _FakeStorage:
    def __init__(self, payload: bytes = b"fake-image-bytes") -> None:
        self.payload = payload
        self.reads: list[str] = []

    async def read_bytes(self, object_key: str) -> bytes:
        self.reads.append(object_key)
        return self.payload


def _image_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "id": "11111111-1111-4111-8111-000000000001",
        "node_id": "fs:blk:img1",
        "parent_node_id": "fs:node:d",
        "object_key": "kb/u/d/img/img1.png",
        "content_type": "image/png",
        "width": 800,
        "height": 600,
    }
    row.update(overrides)
    return row


def _spec_text_enabled(**image: Any) -> dict[str, Any]:
    base = {"text_enabled": True, "answer_enabled": False}
    base.update(image)
    return {"kb": {"image": base, "normalizer": {"ocr_enabled": True}}}


def _ir_with_heading_image() -> Any:
    from app.rag.ir_schema import IrNode

    return IrNode(
        id="fs:node:d",
        parent_id=None,
        type="document",
        title="文档标题",
        meta={"raw_type": "feishu.page"},
        children=[
            IrNode(
                id="fs:blk:h1",
                parent_id="fs:node:d",
                type="heading",
                title="第一章",
                level=1,
                meta={"raw_type": "feishu.heading1"},
                children=[
                    IrNode(
                        id="fs:blk:img1",
                        parent_id="fs:blk:h1",
                        type="image",
                        meta={"raw_type": "feishu.image", "placeholder": False},
                    )
                ],
            )
        ],
    )


async def test_stage_disabled_makes_no_io() -> None:
    repo = _FakeImageRepo([_image_row()])
    storage = _FakeStorage()
    stage = it.KbImageCaptionStage(
        image_repo=repo,
        storage=storage,
        ocr_fn=lambda _b: ["x" * 100],
        vlm_fn=None,
    )
    chunks, results = await stage.prepare(
        doc_id="d",
        user_id="u",
        root=_ir_with_heading_image(),
        spec={"kb": {"image": {"enabled": True, "text_enabled": False}}},
        start_index=3,
    )
    assert chunks == [] and results == []
    assert repo.listed == [] and storage.reads == []


async def test_stage_emits_caption_chunk_and_heading_path() -> None:
    repo = _FakeImageRepo([_image_row()])
    storage = _FakeStorage()
    stage = it.KbImageCaptionStage(
        image_repo=repo,
        storage=storage,
        ocr_fn=lambda _b: ["图表显示季度营收 1200 万", "增长 20%"],
        vlm_fn=None,
    )
    chunks, results = await stage.prepare(
        doc_id="d",
        user_id="u",
        root=_ir_with_heading_image(),
        spec=_spec_text_enabled(),
        start_index=3,
    )
    assert storage.reads == ["kb/u/d/img/img1.png"]
    assert len(chunks) == 1 and len(results) == 1
    chunk = chunks[0]
    assert chunk.chunk_index == 3
    assert chunk.node_id == "fs:blk:img1"
    assert chunk.kind == "image"
    assert chunk.raw_type == "feishu.image"
    assert chunk.heading_path == ["文档标题", "第一章"]
    assert chunk.image_id == "11111111-1111-4111-8111-000000000001"
    assert "季度营收" in chunk.content
    assert results[0].text_status == "done"
    assert results[0].text_source == "ocr"


async def test_stage_skips_chunk_for_empty_or_failed() -> None:
    async def _empty_vlm(*_args: Any, **_kwargs: Any) -> str:
        return ""

    async def _raise_vlm(*_args: Any, **_kwargs: Any) -> str:
        raise RuntimeError("vlm down")

    # OCR 成功但空 + VLM 空 → empty
    repo = _FakeImageRepo([_image_row()])
    stage = it.KbImageCaptionStage(
        image_repo=repo,
        storage=_FakeStorage(),
        ocr_fn=lambda _b: [],
        vlm_fn=_empty_vlm,
    )
    chunks, results = await stage.prepare(
        doc_id="d",
        user_id="u",
        root=_ir_with_heading_image(),
        spec=_spec_text_enabled(vlm_fallback_enabled=True),
        start_index=0,
    )
    assert chunks == [] and results[0].text_status == "empty"

    # OCR 失败 + VLM 失败 → failed
    def _ocr_raise(_b: bytes) -> list[str]:
        raise RuntimeError("ocr down")

    repo = _FakeImageRepo([_image_row()])
    stage = it.KbImageCaptionStage(
        image_repo=repo,
        storage=_FakeStorage(),
        ocr_fn=_ocr_raise,
        vlm_fn=_raise_vlm,
    )
    chunks, results = await stage.prepare(
        doc_id="d",
        user_id="u",
        root=_ir_with_heading_image(),
        spec=_spec_text_enabled(vlm_fallback_enabled=True),
        start_index=0,
    )
    assert chunks == [] and results[0].text_status == "failed"


async def test_stage_vlm_path_uses_data_url() -> None:
    seen: list[tuple[dict[str, str], str]] = []

    async def _vlm(prompt_vars: dict[str, str], data_url: str, _cfg: Any) -> str:
        seen.append((prompt_vars, data_url))
        return json.dumps({"image_class": "截图", "caption": "界面截图"}, ensure_ascii=False)

    repo = _FakeImageRepo([_image_row(content_type="image/jpeg")])
    stage = it.KbImageCaptionStage(
        image_repo=repo,
        storage=_FakeStorage(b"raw-bytes"),
        ocr_fn=lambda _b: [],
        vlm_fn=_vlm,
    )
    chunks, results = await stage.prepare(
        doc_id="d",
        user_id="u",
        root=_ir_with_heading_image(),
        spec=_spec_text_enabled(),
        start_index=0,
    )
    assert len(chunks) == 1
    assert results[0].text_source == "vlm"
    assert seen and seen[0][0]["caption_max_chars"] == "500"
    assert seen[0][1].startswith("data:image/jpeg;base64,")


# ---------------------------------------------------------------------------
# 生产分支覆盖（语言判定 / VLM 调用构造 / 读取失败 / 引擎枚举 / 配置回落）
# ---------------------------------------------------------------------------


def test_detect_language_branches() -> None:
    assert it._detect_language("") == "zh"
    assert it._detect_language("季度营收") == "zh"
    assert it._detect_language("quarterly revenue") == "en"


def test_load_config_malformed_values_fall_back_to_defaults() -> None:
    cfg = it.load_image_text_config(
        {
            "kb": {
                "image": {
                    "ocr_min_chars": "30",
                    "caption_max_chars": 99,  # 低于下限 100
                    "ocr_text_max_chars": True,
                    "vlm_timeout_s": 999,
                    "vlm_max_tokens": 100,
                    "vlm_fallback_enabled": None,
                }
            }
        }
    )
    assert cfg.ocr_min_chars == 30
    assert cfg.caption_max_chars == 500
    assert cfg.ocr_text_max_chars == 1000
    assert cfg.vlm_timeout_s == 30
    assert cfg.vlm_max_tokens == 1024
    assert cfg.vlm_fallback_enabled is True  # 仅 False 关闭


def test_image_node_context_with_catalog_path() -> None:
    from app.rag.ir_schema import IrNode

    root = IrNode(
        id="fs:node:d",
        parent_id=None,
        type="document",
        title="文档",
        catalog_path=["目录"],
        meta={"raw_type": "feishu.page"},
        children=[
            IrNode(
                id="fs:blk:h1",
                parent_id="fs:node:d",
                type="heading",
                title="章节",
                level=1,
                meta={"raw_type": "feishu.heading1"},
                children=[
                    IrNode(id="fs:blk:img1", parent_id="fs:blk:h1", type="image", meta={"raw_type": "feishu.image"})
                ],
            ),
            IrNode(id="fs:blk:img2", parent_id="fs:node:d", type="image", meta={"raw_type": "feishu.image"}),
        ],
    )
    contexts = it.image_node_context(root)
    assert contexts["fs:blk:img1"]["heading_path"] == ["目录", "文档", "章节"]
    assert contexts["fs:blk:img2"]["heading_path"] == ["目录", "文档", "章节"]
    assert contexts["fs:blk:img1"]["raw_type"] == "feishu.image"


async def test_stage_skips_done_rows_and_gate_without_dimensions() -> None:
    """P2-5 跳过 text_status=done；P2-8 无后端自证宽高的行不进 OCR/VLM。"""
    rows = [
        _image_row(id="11111111-1111-4111-8111-000000000001", text_status="done"),
        _image_row(id="22222222-2222-4222-8222-000000000002", width=None),
        _image_row(id="33333333-3333-4333-8333-000000000003", height=0),
        _image_row(id="44444444-4444-4444-8444-000000000004", text_status="pending"),
    ]
    repo = _FakeImageRepo(rows)
    storage = _FakeStorage()
    stage = it.KbImageCaptionStage(
        image_repo=repo,
        storage=storage,
        ocr_fn=lambda _b: ["x" * 100],
        vlm_fn=None,
    )
    chunks, results = await stage.prepare(
        doc_id="d",
        user_id="u",
        root=_ir_with_heading_image(),
        spec=_spec_text_enabled(),
        start_index=0,
    )
    # 仅最后一行（done 跳过、无宽高门跳过）被处理
    assert storage.reads == ["kb/u/d/img/img1.png"]
    assert len(results) == 1
    assert len(chunks) == 1


def test_image_text_meta_shape_zero_omission() -> None:
    results = [
        it.ImageTextResult(image_id="1", text_status="done", text_source="ocr", ocr_text="a", caption="a"),
        it.ImageTextResult(image_id="2", text_status="failed", text_source=None, ocr_text=None, caption=None),
    ]
    assert it.image_text_meta(results) == {"done": 1, "failed": 1}
    assert it.image_text_meta([]) == {}


async def test_stage_read_failure_marks_failed_without_chunk() -> None:
    class _BrokenStorage:
        async def read_bytes(self, object_key: str) -> bytes:
            raise OSError("minio down")

    repo = _FakeImageRepo([_image_row()])
    stage = it.KbImageCaptionStage(
        image_repo=repo,
        storage=_BrokenStorage(),
        ocr_fn=lambda _b: ["x" * 100],
        vlm_fn=None,
    )
    chunks, results = await stage.prepare(
        doc_id="d",
        user_id="u",
        root=_ir_with_heading_image(),
        spec=_spec_text_enabled(),
        start_index=0,
    )
    assert chunks == []
    assert results[0].text_status == "failed"


async def test_stage_engine_not_paddle_skips_ocr_and_uses_vlm() -> None:
    calls: list[bytes] = []

    def _ocr(data: bytes) -> list[str]:
        calls.append(data)
        return ["不应被调用"]

    async def _vlm(_vars: dict[str, str], _url: str, _cfg: Any) -> str:
        return ""

    repo = _FakeImageRepo([_image_row()])
    stage = it.KbImageCaptionStage(
        image_repo=repo,
        storage=_FakeStorage(),
        ocr_fn=_ocr,
        vlm_fn=_vlm,
    )
    spec = _spec_text_enabled()
    spec["kb"]["normalizer"] = {"ocr_enabled": True, "ocr_engine": "rapidocr"}
    chunks, results = await stage.prepare(
        doc_id="d", user_id="u", root=_ir_with_heading_image(), spec=spec, start_index=0
    )
    assert calls == []  # 枚举外引擎不静默换引擎
    assert results[0].text_status == "empty"


async def test_call_vision_builds_model_and_renders_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class _Msg:
        content = '{"image_class":"图表","caption":"营收"}'

    class _Model:
        def __init__(self) -> None:
            self.messages: list[Any] = []

        async def ainvoke(self, messages: list[Any]) -> Any:
            self.messages = messages
            return _Msg()

    model = _Model()

    def _build(alias: str, *, thinking: str, max_tokens: int) -> Any:
        captured.update(alias=alias, thinking=thinking, max_tokens=max_tokens)
        return model

    monkeypatch.setattr(it, "_build_vision_model", _build)
    stage = it.KbImageCaptionStage(mapping_provider=lambda: {"vision": "chat-multimodal-glm"})
    cfg = it.load_image_text_config(
        {"kb": {"image": {"vlm_max_tokens": 512}}, "vision": {"thinking": "low"}}
    )
    raw = await stage._call_vision(
        {"image_classes": it.image_classes_prompt(), "query_lang": "zh", "caption_max_chars": "500"},
        "data:image/png;base64,AAAA",
        cfg,
    )
    assert raw.startswith('{"image_class"')
    assert captured == {"alias": "chat-multimodal-glm", "thinking": "low", "max_tokens": 512}
    assert len(model.messages) == 2
    system_text = model.messages[0].content
    assert "流程图" in system_text and "500" in system_text


async def test_call_vision_missing_alias_raises() -> None:
    stage = it.KbImageCaptionStage(mapping_provider=lambda: {})
    with pytest.raises(RuntimeError):
        await stage._call_vision(
            {"image_classes": "x", "query_lang": "zh", "caption_max_chars": "500"},
            "data:image/png;base64,AAAA",
            it.load_image_text_config({}),
        )


async def test_apply_text_results_empty_is_noop() -> None:
    await it.KbImageTextRepository().apply_text_results("d", [])


async def test_minio_read_seam_streams_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.rag import storage as storage_module

    closed: list[Any] = []

    class _Resp:
        pass

    response = _Resp()

    async def _open(object_key: str, *, client: Any = None) -> Any:
        assert object_key == "kb/u/d/img/i.png"
        return response

    async def _iter(resp: Any, *, chunk_size: int = 0):
        assert resp is response
        yield b"ab"
        yield b"cd"

    def _close(resp: Any) -> None:
        closed.append(resp)

    monkeypatch.setattr(storage_module, "open_kb_object_stream", _open)
    monkeypatch.setattr(storage_module, "iter_kb_object_stream", _iter)
    monkeypatch.setattr(storage_module, "close_kb_object_stream", _close)
    seam = it._MinioReadSeam(lambda: object())
    assert await seam.read_bytes("kb/u/d/img/i.png") == b"abcd"
    assert closed == [response]


def test_recognize_image_bytes_uses_paddle_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    from PIL import Image

    from app.rag.normalizers import paddle_engine

    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), "white").save(buffer, format="PNG")
    calls: list[Any] = []

    def _get_engine() -> Any:
        return object()

    def _recognize(engine: Any, *, image: Any) -> list[str]:
        calls.append((engine, image))
        return ["第一行", "第二行"]

    monkeypatch.setattr(paddle_engine, "get_engine", _get_engine)
    monkeypatch.setattr(paddle_engine, "recognize_lines", _recognize)
    lines = it.recognize_image_bytes(buffer.getvalue())
    assert lines == ["第一行", "第二行"]
    assert calls and calls[0][1].size == (2, 2)

