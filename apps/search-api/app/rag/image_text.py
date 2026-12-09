"""KB 图片文本化：OCR → VLM 兜底 → caption（REQ-072/A58，KB 图片管线批 3）。

契约锚点：
- 方案 `.zcode/plans/plan-kb-image-pipeline-20261208.md` §3.F（F1：OCR 维持后端进程内、
  只吃沙箱净化件）与 §3.E 失败语义矩阵；
- nacos-config.md v1.63 §3 `kb.image` 12 键（`text_enabled`/`ocr_min_chars`/
  `caption_max_chars`/`ocr_text_max_chars`/`vlm_timeout_s`/`vlm_max_tokens`/
  `vlm_fallback_enabled`）+ §1 prompts `kb.image_caption`；
- 探针报告 P0-5/P0-6（caption 类别集与 OCR 阈值依据）：四值枚举
  {图表, 截图, 照片, 流程图} +「不确定归截图」兜底；OCR 有效字符 <30 → VLM。

分层纪律：
- 纯函数（分流/拼接/结构化输出校验）与 IO（MinIO 读/OCR/VLM）分离——单测全假体；
- 只读**净化件**字节（img-OQ-03=F1：原图对象仅审计保留，不参与本模块任何处理）；
- 文本化任何失败都不上调文档失败（图片是文档附属物）；`text_status` 四态
  pending/done/empty/failed 由本模块产出；
- 图片级异常只记类名（零内容回显、零 token/URL 回显）。

依赖方向：`rag.pipeline → rag.image_text → {rag.storage, rag.normalizers.paddle_engine,
agent.prompts, config_center}`；**不 import services**（VLM 模型构造在本模块按
`services.vision_service.build_vision_model` 同形自持，零签名波及）。
"""

import asyncio
import base64
import json
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.agent.prompts import render_prompt, resolve_prompt
from app.core.logger import BusinessLog
from app.rag.chunker import Chunk, content_hash, estimate_tokens

__all__ = [
    "IMAGE_CLASSES",
    "ImageTextConfig",
    "ImageTextResult",
    "KbImageCaptionStage",
    "KbImageTextRepository",
    "assemble_caption",
    "image_classes_prompt",
    "image_node_context",
    "image_text_meta",
    "load_image_text_config",
    "parse_caption_payload",
    "read_image_text_enabled",
    "should_use_vlm",
    "textualize_image",
    "valid_char_count",
]

#: VLM 兼分类四值枚举（探针 P0-5 / E5：截图是事实兜底类）
IMAGE_CLASSES: tuple[str, ...] = ("图表", "截图", "照片", "流程图")

#: 类别定义句（注入 `{{image_classes}}`；「不确定归截图」兜底规则）
_IMAGE_CLASS_DEFINITIONS: dict[str, str] = {
    "图表": "以坐标轴、图例或数据可视化呈现数值关系的图像（曲线/柱状/饼图等）",
    "截图": "软件界面、网页、终端或文档页面的屏幕截取（无法确定类别时归此）",
    "照片": "相机拍摄的真实场景影像（人物/景物/物品等）",
    "流程图": "用箭头与方框表达步骤、流程或架构关系的示意图",
}

_VLM_PROMPT_KEY = "kb.image_caption"
_VLM_MODEL_PROVIDER = "openai_reasoning"

#: 空/失败语义常量（kb_images.text_status 四态）
TEXT_STATUS_DONE = "done"
TEXT_STATUS_EMPTY = "empty"
TEXT_STATUS_FAILED = "failed"

#: 文档级文本化预算（秒；P2-5——与 sandbox_timeout_s 同量级代码常量）。到期后
#: 剩余图片行保持 pending（下次重切续做），不无限阻塞文档 ready。
IMAGE_TEXT_BUDGET_S: int = 120
#: 宽高值域（P2-8：与 data-model §1.23 / 后端 finalize 值域一致——后端自证净化件）
_MAX_IMAGE_DIMENSION = 16384


def _valid_dimension(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= _MAX_IMAGE_DIMENSION


def image_text_meta(results: Sequence["ImageTextResult"]) -> dict[str, int]:
    """`parse_meta.feishu.image_text` 块（`{done, empty, failed}`——0 值键省略）。"""
    counts = {TEXT_STATUS_DONE: 0, TEXT_STATUS_EMPTY: 0, TEXT_STATUS_FAILED: 0}
    for result in results:
        if result.text_status in counts:
            counts[result.text_status] += 1
    return {key: value for key, value in counts.items() if value}


def image_classes_prompt() -> str:
    """类别集注入串：四值 + 每类定义句 + 「不确定归截图」兜底。"""
    parts = [f"{name}：{_IMAGE_CLASS_DEFINITIONS[name]}" for name in IMAGE_CLASSES]
    return "；".join(parts) + "。不确定时一律归入「截图」。"


# ---------------------------------------------------------------------------
# 配置投影
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ImageTextConfig:
    """`kb.image` + `kb.normalizer` + `vision` 投影（缺键回落契约缺省——灰度安全）。"""

    enabled: bool
    text_enabled: bool
    answer_enabled: bool
    vlm_fallback_enabled: bool
    ocr_min_chars: int
    caption_max_chars: int
    ocr_text_max_chars: int
    vlm_timeout_s: int
    vlm_max_tokens: int
    ocr_enabled: bool
    ocr_engine: str
    vision_thinking: str


def _int_or(value: Any, default: int, *, floor: int = 0, ceil: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < floor:
        return default
    if ceil is not None and value > ceil:
        return default
    return value


def _image_section(spec: Mapping[str, Any] | None) -> Mapping[str, Any]:
    kb = spec.get("kb") if isinstance(spec, Mapping) else None
    image = kb.get("image") if isinstance(kb, Mapping) else None
    return image if isinstance(image, Mapping) else {}


def load_image_text_config(spec: Mapping[str, Any] | None) -> ImageTextConfig:
    """Agent Spec 快照 → 文本化配置（严格布尔判关；数值越界回落契约缺省）。"""
    image = _image_section(spec)
    kb = spec.get("kb") if isinstance(spec, Mapping) else None
    normalizer = kb.get("normalizer") if isinstance(kb, Mapping) else None
    normalizer = normalizer if isinstance(normalizer, Mapping) else {}
    vision = spec.get("vision") if isinstance(spec, Mapping) else None
    vision = vision if isinstance(vision, Mapping) else {}
    return ImageTextConfig(
        enabled=image.get("enabled") is True,
        text_enabled=image.get("text_enabled") is True,
        answer_enabled=image.get("answer_enabled") is True,
        vlm_fallback_enabled=image.get("vlm_fallback_enabled") is not False,
        ocr_min_chars=_int_or(image.get("ocr_min_chars"), 30, floor=0, ceil=500),
        caption_max_chars=_int_or(image.get("caption_max_chars"), 500, floor=100, ceil=2000),
        ocr_text_max_chars=_int_or(image.get("ocr_text_max_chars"), 1000, floor=0, ceil=4000),
        vlm_timeout_s=_int_or(image.get("vlm_timeout_s"), 30, floor=5, ceil=120),
        vlm_max_tokens=_int_or(image.get("vlm_max_tokens"), 1024, floor=256),
        ocr_enabled=normalizer.get("ocr_enabled", True) is not False,
        ocr_engine=str(normalizer.get("ocr_engine") or "paddleocr"),
        vision_thinking=str(vision.get("thinking") or "on"),
    )


def read_image_text_enabled(spec: Mapping[str, Any] | None) -> bool:
    """`kb.image.text_enabled` 严格布尔读取（pipeline 阶段闸门——缺失=false）。"""
    return _image_section(spec).get("text_enabled") is True


# ---------------------------------------------------------------------------
# 纯函数：分流 / 拼接 / 结构化输出
# ---------------------------------------------------------------------------


def valid_char_count(text: str | None) -> int:
    """OCR 有效字符数（去除全部空白——分流判据唯一口径）。"""
    return len("".join((text or "").split()))


def should_use_vlm(ocr_text: str | None, *, ocr_min_chars: int) -> bool:
    """OCR 有效字符数 < `ocr_min_chars` → 触发 VLM（含 OCR 空）。"""
    return valid_char_count(ocr_text) < max(0, int(ocr_min_chars))


def assemble_caption(
    vlm_caption: str | None,
    ocr_text: str | None,
    *,
    caption_max_chars: int,
    ocr_text_max_chars: int,
) -> str:
    """VLM 概述 + OCR 文本拼接（各受独立上限约束；单侧缺省则只出另一侧）。"""
    vlm_part = (vlm_caption or "").strip()[: max(0, int(caption_max_chars))]
    ocr_part = (ocr_text or "").strip()[: max(0, int(ocr_text_max_chars))]
    if vlm_part and ocr_part:
        return f"{vlm_part}\n{ocr_part}"
    return vlm_part or ocr_part


def parse_caption_payload(raw: str) -> tuple[str, str] | None:
    """VLM 输出严格校验：JSON 对象 + `image_class` ∈ 四值 + 非空 `caption`。

    非法/代码围栏/缺键/类别枚举外/空概述 → None（调用方重试 1 次后按失败）。
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text.startswith("```"):
        return None
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, Mapping):
        return None
    image_class = payload.get("image_class")
    caption = payload.get("caption")
    if image_class not in IMAGE_CLASSES:
        return None
    if not isinstance(caption, str) or not caption.strip():
        return None
    return (str(image_class), caption.strip())


# ---------------------------------------------------------------------------
# 文本化主流程（注入假体）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ImageTextResult:
    """单图文本化产物（pipeline 写回 kb_images + 组装 caption chunk 的原料）。"""

    image_id: str
    text_status: str
    text_source: str | None
    ocr_text: str | None
    caption: str | None
    image_class: str | None = None


async def textualize_image(
    *,
    image_id: str,
    ocr_text: str | None,
    vlm_call: Callable[[], Any],
    config: ImageTextConfig,
) -> ImageTextResult:
    """OCR→VLM 兜底决策（零 IO：`vlm_call` 为注入的异步调用）。

    失败语义（契约 §3.E 矩阵）：
    - OCR 足够（≥ocr_min_chars）→ 直接用 OCR（零 VLM 调用）；
    - OCR 不足且 VLM 兜底开 → VLM 结构化输出，成功则 caption=概述+OCR；
      结构非法/异常重试 1 次（共 2 次）；
    - OCR 失败 + VLM 也失败 → failed；OCR 空 + VLM 空 → empty；
    - OCR 有部分文本（不足阈值）但 VLM 失败 → 仍出 OCR 文本（不上调失败）。
    """
    ocr_clean = (ocr_text or "").strip()
    ocr_valid = valid_char_count(ocr_clean) > 0
    use_vlm = should_use_vlm(ocr_clean, ocr_min_chars=config.ocr_min_chars)

    if not use_vlm or not config.vlm_fallback_enabled:
        if ocr_valid:
            return ImageTextResult(
                image_id=image_id,
                text_status=TEXT_STATUS_DONE,
                text_source="ocr",
                ocr_text=ocr_clean[: config.ocr_text_max_chars] or None,
                caption=ocr_clean[: config.caption_max_chars],
            )
        return ImageTextResult(
            image_id=image_id,
            text_status=TEXT_STATUS_EMPTY,
            text_source=None,
            ocr_text=None,
            caption=None,
        )

    parsed: tuple[str, str] | None = None
    vlm_empty = False
    for _attempt in range(2):  # 结构非法/异常重试 1 次（共 2 次）
        try:
            raw = await vlm_call()
        except Exception:  # noqa: BLE001 —— 重试语义归本层；异常类名不落库
            continue
        if not isinstance(raw, str) or not raw.strip():
            vlm_empty = True
            break
        parsed = parse_caption_payload(raw)
        if parsed is not None:
            break

    if parsed is not None:
        image_class, vlm_caption = parsed
        caption = assemble_caption(
            vlm_caption,
            ocr_clean or None,
            caption_max_chars=config.caption_max_chars,
            ocr_text_max_chars=config.ocr_text_max_chars,
        )
        if not caption.strip():  # 防御（parse 已拒空概述）
            return ImageTextResult(
                image_id=image_id,
                text_status=TEXT_STATUS_EMPTY,
                text_source=None,
                ocr_text=None,
                caption=None,
                image_class=image_class,
            )
        return ImageTextResult(
            image_id=image_id,
            text_status=TEXT_STATUS_DONE,
            text_source="ocr_vlm" if ocr_valid else "vlm",
            ocr_text=ocr_clean[: config.ocr_text_max_chars] or None,
            caption=caption,
            image_class=image_class,
        )

    if ocr_valid:
        return ImageTextResult(
            image_id=image_id,
            text_status=TEXT_STATUS_DONE,
            text_source="ocr",
            ocr_text=ocr_clean[: config.ocr_text_max_chars] or None,
            caption=ocr_clean[: config.caption_max_chars],
        )
    if vlm_empty:
        return ImageTextResult(
            image_id=image_id,
            text_status=TEXT_STATUS_EMPTY,
            text_source=None,
            ocr_text=None,
            caption=None,
        )
    return ImageTextResult(
        image_id=image_id,
        text_status=TEXT_STATUS_FAILED,
        text_source=None,
        ocr_text=None,
        caption=None,
    )


# ---------------------------------------------------------------------------
# 图片节点上下文（heading_path 继承最近标题链——与 chunker 同一物化口径）
# ---------------------------------------------------------------------------


def image_node_context(root: Any) -> dict[str, dict[str, Any]]:
    """IR 树 → 图片节点上下文 {node_id: {heading_path, loc, raw_type}}。

    复用 chunker `_DocState` 的 heading 轨迹物化（目录链/接缝去重/回显剔除全继承），
    保证 caption chunk 的 heading_path 与正文 chunk 同一口径。
    """
    from app.rag.chunker import (  # noqa: PLC0415
        ChunkingConfig,
        _DocState,
        _build_chain,
        _walk_document,
    )
    from app.rag.ir_schema import IrNodeType

    catalog = [seg for seg in (getattr(root, "catalog_path", None) or []) if seg]
    has_catalog = bool(catalog)
    title = getattr(root, "title", None) or ""
    chain = _build_chain(catalog, title)
    state = _DocState(
        document_id=None,
        cfg=ChunkingConfig(),
        base_path=[*catalog, *([title] if title else [])],
        chain=chain,
        chain_set=frozenset(chain),
        has_catalog=has_catalog,
        echo_open=has_catalog,
    )
    out: dict[str, dict[str, Any]] = {}
    for node in _walk_document(root):
        if node.type is IrNodeType.HEADING:
            state.heading_enter(node)
            continue
        if node.type is IrNodeType.IMAGE:
            out[node.id] = {
                "heading_path": list(state.heading_path),
                "loc": node.loc.model_dump(exclude_none=True) if node.loc is not None else None,
                "raw_type": node.meta.get("raw_type"),
            }
    return out


# ---------------------------------------------------------------------------
# 阶段层：caption chunk 发射 + kb_images 写回
# ---------------------------------------------------------------------------


class KbImageCaptionStage:
    """单文档图片文本化阶段（pipeline chunking 段内调用；零异常上调文档级）。

    注入面（生产缺省走真组件；单测全假体）：`image_repo` / `storage` / `ocr_fn` /
    `vlm_fn` / `mapping_provider` / `minio_client_factory`。
    """

    def __init__(
        self,
        *,
        image_repo: Any | None = None,
        storage: Any | None = None,
        ocr_fn: Callable[[bytes], list[str]] | None = None,
        vlm_fn: Callable[[dict[str, str], str, ImageTextConfig], Any] | None = None,
        mapping_provider: Callable[[], Mapping[str, Any] | None] | None = None,
        minio_client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._image_repo = image_repo
        self._storage = storage
        self._ocr_fn = ocr_fn or recognize_image_bytes
        self._vlm_fn = vlm_fn
        self._mapping_provider = mapping_provider or (lambda: None)
        self._minio_client_factory = minio_client_factory

    # ---- 惰性装配（生产形态）----

    def _repo(self) -> Any:
        if self._image_repo is None:
            self._image_repo = KbImageTextRepository()
        return self._image_repo

    def _storage_seam(self) -> Any:
        if self._storage is None:
            self._storage = _MinioReadSeam(self._minio_client_factory)
        return self._storage

    def _vision_fn(self) -> Any:
        if self._vlm_fn is None:
            self._vlm_fn = self._call_vision
        return self._vlm_fn

    # ---- 主入口 ----

    async def prepare(
        self,
        *,
        doc_id: str,
        user_id: str,
        root: Any,
        spec: Mapping[str, Any] | None,
        start_index: int,
    ) -> tuple[list[Chunk], list[ImageTextResult]]:
        """产出 caption chunk 序列 + 逐图写回结果（`text_enabled=false` 零 IO）。"""
        if not read_image_text_enabled(spec):
            return [], []
        config = load_image_text_config(spec)
        rows = await self._repo().list_stored_images(doc_id)
        if not rows:
            return [], []
        contexts = image_node_context(root)
        chunks: list[Chunk] = []
        results: list[ImageTextResult] = []
        storage = self._storage_seam()
        ocr_fn = self._ocr_fn
        vlm_fn = self._vision_fn()
        title_text = f"{getattr(root, 'title', '') or ''}"
        # P2-5：文档级预算——到期后剩余图片保持 pending（下次重切续做）；P2-8：仅后端
        # 自证宽高（非空且值域通过）的 stored 行才进 OCR/VLM（非净化件不交解码器）。
        deadline = time.monotonic() + IMAGE_TEXT_BUDGET_S
        skipped_deadline = 0
        skipped_gate = 0

        for row in rows:
            if row.get("text_status") == TEXT_STATUS_DONE:
                continue  # 重切跳过已完成行（不重复付 OCR/VLM 成本）
            if not (_valid_dimension(row.get("width")) and _valid_dimension(row.get("height"))):
                skipped_gate += 1
                continue
            if time.monotonic() > deadline:
                skipped_deadline += 1
                continue
            image_id = str(row.get("id"))
            object_key = str(row.get("object_key") or "")
            ocr_text: str | None = None
            try:
                data = await storage.read_bytes(object_key)
            except Exception as exc:  # noqa: BLE001 —— 图片级失败不上调文档级
                _warn_image("图片净化件读取失败", image_id, exc)
                results.append(
                    ImageTextResult(
                        image_id=image_id,
                        text_status=TEXT_STATUS_FAILED,
                        text_source=None,
                        ocr_text=None,
                        caption=None,
                    )
                )
                continue
            if config.ocr_enabled and config.ocr_engine == "paddleocr":
                try:
                    lines = await asyncio.to_thread(ocr_fn, data)
                    ocr_text = "\n".join(str(line) for line in (lines or [])).strip()
                except Exception as exc:  # noqa: BLE001 —— OCR 失败 → VLM 兜底
                    _warn_image("OCR 失败（转 VLM 兜底）", image_id, exc)
            # 引擎枚举外/未实装（rapidocr 为 M3+ 复核线）不静默换引擎：ocr_text 保持
            # None → OCR 有效字符数 0 → VLM 兜底（复用 kb.normalizer 既有通道语义）
            content_type = str(row.get("content_type") or "image/png")
            prompt_vars = {
                "image_classes": image_classes_prompt(),
                "query_lang": _detect_language(f"{title_text}{ocr_text or ''}"),
                "caption_max_chars": str(config.caption_max_chars),
            }

            async def _vlm_call(
                _vars: dict[str, str] = prompt_vars,
                _data: bytes = data,
                _ct: str = content_type,
                _cfg: ImageTextConfig = config,
            ) -> str:
                data_url = f"data:{_ct};base64,{base64.b64encode(_data).decode('ascii')}"
                return await vlm_fn(_vars, data_url, _cfg)

            result = await textualize_image(
                image_id=image_id,
                ocr_text=ocr_text,
                vlm_call=_vlm_call,
                config=config,
            )
            results.append(result)
            if result.text_status != TEXT_STATUS_DONE or not result.caption:
                continue
            context = contexts.get(str(row.get("node_id"))) or {}
            chunk = Chunk(
                document_id=doc_id,
                chunk_index=start_index + len(chunks),
                content=result.caption,
                token_count=estimate_tokens(result.caption),
                heading_path=list(context.get("heading_path") or []),
                kind="image",
                raw_type=context.get("raw_type") or "feishu.image",
                node_id=str(row.get("node_id") or ""),
                loc=context.get("loc"),
                references=[],
                char_start=0,
                char_end=0,
                content_hash=content_hash(result.caption),
                image_id=image_id,
            )
            chunks.append(chunk)
        BusinessLog(
            message=(
                "kb 图片文本化完成："
                f"done={sum(1 for r in results if r.text_status == TEXT_STATUS_DONE)}"
                f" empty={sum(1 for r in results if r.text_status == TEXT_STATUS_EMPTY)}"
                f" failed={sum(1 for r in results if r.text_status == TEXT_STATUS_FAILED)}"
                f" pending_deadline={skipped_deadline} gate_skipped={skipped_gate}"
            ),
            action="kb_image_text",
            entity="kb_document",
            entity_id=doc_id,
        ).info()
        return chunks, results

    async def finalize(self, doc_id: str, results: list[ImageTextResult]) -> None:
        """写回 kb_images（text_status/text_source/ocr_text/caption + chunk_id）。"""
        if results:
            await self._repo().apply_text_results(doc_id, results)

    # ---- 生产 VLM 调用 ----

    async def _call_vision(
        self, prompt_vars: dict[str, str], data_url: str, config: ImageTextConfig
    ) -> str:
        # 模型别名直连 config_center 模型映射（mapping_provider → _default_model_mapping；
        # 不再读 spec["model_mapping"] 死路径——模型映射是独立 dataId）
        mapping = self._mapping_provider() or {}
        alias = str(mapping.get("vision") or "") if isinstance(mapping, Mapping) else ""
        if not alias:
            raise RuntimeError("model.mapping.vision 别名缺失")
        template = resolve_prompt(_VLM_PROMPT_KEY)
        system_prompt = render_prompt(template, prompt_vars)
        model = _build_vision_model(
            alias, thinking=config.vision_thinking, max_tokens=config.vlm_max_tokens
        )
        messages = _build_vision_messages(system_prompt, data_url)
        async with asyncio.timeout(config.vlm_timeout_s):
            message = await model.ainvoke(messages)
        return _extract_text(message)


class KbImageTextRepository:
    """kb_images 文本化写回仓储（短事务自管 session——图外组件例外口径）。"""

    def __init__(self, session_factory: Any | None = None) -> None:
        self._session_factory = session_factory

    def _factory(self) -> Any:
        if self._session_factory is None:
            from app.db.session import get_session_factory  # noqa: PLC0415

            self._session_factory = get_session_factory()
        return self._session_factory

    async def list_stored_images(self, doc_id: str) -> list[dict[str, Any]]:
        from sqlalchemy import select  # noqa: PLC0415

        from app.db.models.kb_image import KbImage  # noqa: PLC0415

        async with self._factory()() as session:
            rows = (
                await session.scalars(
                    select(KbImage)
                    .where(
                        KbImage.doc_id == uuid.UUID(str(doc_id)),
                        KbImage.status == "stored",
                        KbImage.object_key.is_not(None),
                        # P2-8：后端自证宽高（非空 + 值域）——过滤未报告尺寸的行
                        KbImage.width.is_not(None),
                        KbImage.height.is_not(None),
                        KbImage.width >= 1,
                        KbImage.width <= _MAX_IMAGE_DIMENSION,
                        KbImage.height >= 1,
                        KbImage.height <= _MAX_IMAGE_DIMENSION,
                    )
                    .order_by(KbImage.created_at.asc(), KbImage.id.asc())
                )
            ).all()
            return [
                {
                    "id": str(row.id),
                    "node_id": row.node_id,
                    "parent_node_id": row.parent_node_id,
                    "object_key": row.object_key,
                    "content_type": row.content_type,
                    "width": row.width,
                    "height": row.height,
                    "text_status": row.text_status,
                }
                for row in rows
            ]

    async def apply_text_results(
        self, doc_id: str, results: Sequence[ImageTextResult]
    ) -> None:
        from sqlalchemy import select  # noqa: PLC0415

        from app.db.models.kb import KbChunk  # noqa: PLC0415
        from app.db.models.kb_image import KbImage  # noqa: PLC0415

        if not results:
            return
        doc_uuid = uuid.UUID(str(doc_id))
        image_ids = [r.image_id for r in results]
        async with self._factory()() as session:
            chunk_rows = (
                await session.execute(
                    select(KbChunk.id, KbChunk.meta).where(
                        KbChunk.kb_doc_id == doc_uuid,
                        KbChunk.meta["image_id"].astext.in_(image_ids),
                    )
                )
            ).all()
            chunk_by_image: dict[str, uuid.UUID] = {}
            for chunk_id, meta in chunk_rows:
                if isinstance(meta, Mapping) and meta.get("image_id"):
                    chunk_by_image[str(meta["image_id"])] = chunk_id
            for result in results:
                row = await session.get(KbImage, uuid.UUID(str(result.image_id)))
                if row is None:
                    continue
                row.text_status = result.text_status
                row.text_source = result.text_source
                row.ocr_text = result.ocr_text
                row.caption = result.caption
                row.chunk_id = (
                    chunk_by_image.get(result.image_id)
                    if result.text_status == TEXT_STATUS_DONE
                    else None
                )
            await session.commit()


class _MinioReadSeam:
    """kb 桶净化件读流（分块读入内存——OCR/VLM 输入形态需要完整字节）。"""

    def __init__(self, minio_client_factory: Callable[[], Any] | None = None) -> None:
        self._factory = minio_client_factory

    async def read_bytes(self, object_key: str) -> bytes:
        from app.rag.storage import (  # noqa: PLC0415
            close_kb_object_stream,
            get_kb_minio_client,
            iter_kb_object_stream,
            open_kb_object_stream,
        )

        client = self._factory() if self._factory is not None else get_kb_minio_client()
        response = await open_kb_object_stream(object_key, client=client)
        parts: list[bytes] = []
        try:
            async for chunk in iter_kb_object_stream(response):
                parts.append(chunk)
        finally:
            close_kb_object_stream(response)
        return b"".join(parts)


def recognize_image_bytes(data: bytes) -> list[str]:
    """默认 OCR：净化件字节 → PIL 解码 → PaddleOCR 行流（只吃净化件——F1）。

    重模型经 paddle_engine 惰性单例（既有通道，不设第二套）；PIL 解码只发生在
    净化件上（原图对象不参与文本化）。
    """
    import io  # noqa: PLC0415

    from PIL import Image  # noqa: PLC0415

    from app.rag.normalizers.paddle_engine import get_engine, recognize_lines  # noqa: PLC0415

    image = Image.open(io.BytesIO(data))
    try:
        image.load()
        return recognize_lines(get_engine(), image=image)
    finally:
        close = getattr(image, "close", None)
        if callable(close):
            close()


# ---------------------------------------------------------------------------
# VLM 模型/消息构造（与 services.vision_service.build_vision_model 同形；
# 分层方向：rag 不 import services，故此处自持）
# ---------------------------------------------------------------------------


def _build_vision_model(alias: str, *, thinking: str, max_tokens: int) -> Any:
    import app.utils.reasoning_chat_model  # noqa: F401, PLC0415 —— 注册副作用（幂等）
    from langchain.chat_models import init_chat_model  # noqa: PLC0415
    from pydantic import SecretStr  # noqa: PLC0415

    from app.core.config import litellm_settings  # noqa: PLC0415

    kwargs: dict[str, Any] = {
        "model": alias,
        "model_provider": _VLM_MODEL_PROVIDER,
        "base_url": str(litellm_settings.base_url),
        "api_key": SecretStr(litellm_settings.api_key.get_secret_value()),
        "stream_usage": False,
        "max_tokens": int(max_tokens),
    }
    if thinking == "low":
        kwargs["extra_body"] = {"reasoning_effort": "low"}
    return init_chat_model(**kwargs)


def _build_vision_messages(system_prompt: str, data_url: str) -> list[Any]:
    from langchain_core.messages import HumanMessage, SystemMessage  # noqa: PLC0415

    return [
        SystemMessage(content=system_prompt),
        HumanMessage(
            content=[
                {"type": "text", "text": "请理解这张图片并按系统指令输出 JSON。"},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]
        ),
    ]


def _extract_text(message: Any) -> str:
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def _detect_language(text: str) -> str:
    """轻量语言判定（CJK 字符占比 ≥30% → zh，否则 en——caption 提示词用）。"""
    stripped = "".join((text or "").split())
    if not stripped:
        return "zh"
    cjk = sum(1 for ch in stripped if "\u4e00" <= ch <= "\u9fff")
    return "zh" if cjk / len(stripped) >= 0.3 else "en"


def _warn_image(message: str, image_id: str, exc: BaseException) -> None:
    """图片级告警（只记 image_id + 异常类名——零字节/内容/URL 回显）。"""
    BusinessLog(
        message=f"{message}（{type(exc).__name__}）",
        action="kb_image_text",
        entity="kb_image",
        entity_id=image_id,
    ).warning()
