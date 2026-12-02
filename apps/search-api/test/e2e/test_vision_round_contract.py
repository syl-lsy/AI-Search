"""e2e：附图轮真模型契约（M4 批次 3，REQ-025——规格 §4.10 e2e 面，T11 真模型标注）。

**T11 真模型 e2e 标注（挂门禁甄别白名单）**：依赖 .env.test 的 litellm :4100 凭证
（缺凭证整文件 skip——环境性红沿单跑回执纪律）；e2e conftest 不自起 infra（真服务
真端口 18000，session 启动）。运行时合成确定标记值的表格 PNG——**渲染优先 matplotlib
Agg（探针同款已实证转写保真满分），matplotlib 不在依赖面时回落 PIL truetype 大字号
（≥24px，Helvetica.ttc）；弃用 PIL 默认位图字体（~11px）**：位图小字体曾把标记值里
的连字符误读成冒号（首跑实证 `MT4B3:7718`），定性=夹具渲染歧义非产品缺陷；
标记值同时取无标点形态（消除分隔符字形歧义类）。**有图/无图分两条独立用例**
（避免单用例双倍时延）。

断言面（规格 §4.10 e2e）：
- 有图：答案含图中标记值（视觉转写→synthesis 全链吃文字）；attached_images 四键齐；
  帧序无新事件类型（§7.4 序列与无图轮同构——FAST_TRUNK 主干复用）；附图轮首 stage
  时延 ≤1s 仍成立（F2：vision 转写不阻塞首 stage——图外前置步骤钉死位置）；时延
  记档（stdout 留痕）；
- 无图：G3 对照——同一断言面 minus 附图键（attached_images/vision 零键）。
"""

import base64
import io
import json
import time
from pathlib import Path

import httpx
import pytest

from dotenv import dotenv_values

from test.integration.test_sse import _assert_stream_headers
from test.e2e.test_fast_round_contract import FAST_TRUNK

#: T11 真模型门：.env.test litellm 凭证在场才活跃（缺凭证 skip——挂门禁甄别白名单）
_ROOT = Path(__file__).resolve().parents[4]
_ENV_TEST = dotenv_values(_ROOT / ".env.test")
_LITELLM_READY = bool(_ENV_TEST.get("LITELLM_API_KEY")) and bool(
    _ENV_TEST.get("LITELLM_BASE_URL")
)

pytestmark = [
    pytest.mark.skipif(
        not _LITELLM_READY,
        reason="缺 .env.test LITELLM_ 凭证（T11 真模型 e2e）——附图轮契约用例跳过",
    ),
]

#: 单轮 SSE 收流上限（附图轮 P50≤45s 裁决③口径 + 无图轮 120s 轮预算余量）
SSE_ROUND_TIMEOUT_S = 150.0
#: F2：首 stage ≤1s 结构性保证（vision 转写不得阻塞首 stage）
FIRST_STAGE_DEADLINE_S = 1.0
#: §7.4 已冻结事件类型集（帧序无新事件类型断言的基准面）
KNOWN_EVENT_TYPES = frozenset(
    {"stage", "sources", "images", "token", "thinking", "done", "error", "followups",
     "context_compact", "fallback_token", "approval_requested", "approval_resolved"}
)

#: 表格标记值（确定性——答案断言锚点）。**无标点形态**：旧值 `MT4B3-7718` 的连字符
#: 在小字号位图下被视觉模型读成冒号（首跑实证 `MT4B3:7718`）——改用纯字母数字以消除
#: 分隔符字形歧义类误读（字母 X 与数字字形在小字号下区分度也足够）。
_TABLE_MARKER_VALUE = "MT4B3X7718"
_QUERY = "图片里表格中的编号是多少？只回答编号内容。"

#: 表格渲染参数（白底黑字、同结构：表头 + 数据行，数据行含标记值单元格）
_TABLE_ROWS: tuple[tuple[str, str], ...] = (
    ("item_code", "value"),
    ("sample", _TABLE_MARKER_VALUE),
)
_TABLE_BORDER_PX = 2
#: truetype 字号下限（≥24px 清晰可辨；旧位图字体约 11px）
_PIL_FONT_SIZE = 32


def _synthetic_table_png() -> str:
    """合成确定标记值表格 PNG 并包成 data URL（形态与批次 0 实证一致）。"""
    return "data:image/png;base64," + base64.b64encode(_render_table_png()).decode()


def _render_table_png() -> bytes:
    """渲染表格 PNG：优先 matplotlib Agg（探针同款，转写保真满分），缺依赖回落 PIL。"""
    try:
        return _render_table_png_matplotlib()
    except ImportError:
        # matplotlib 不在 search-api 依赖面（探针用 uv run --with matplotlib 临时装载）
        return _render_table_png_pil()


def _render_table_png_matplotlib() -> bytes:
    """matplotlib Agg 渲染表格（白底黑字；字号放大到 18pt 保证转写可辨）。"""
    import matplotlib

    matplotlib.use("Agg")  # 无显示环境下只走 Agg 后端
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    figure = Figure(figsize=(4.0, 1.8), dpi=150, facecolor="white")
    FigureCanvasAgg(figure)
    axes = figure.add_subplot(111)
    axes.axis("off")
    table = axes.table(
        cellText=[list(row) for row in _TABLE_ROWS],
        loc="center",
        cellLoc="center",
    )
    table.auto_set_font_size(False)
    table.set_fontsize(18)
    # set_fontsize 后列宽仍是缺省字号实测值——按当前字号重算，避免文字越出单元格框线
    table.auto_set_column_width(col=list(range(len(_TABLE_ROWS[0]))))
    table.scale(1.2, 2.0)
    for cell in table.get_celld().values():
        cell.set_edgecolor("black")
        cell.set_linewidth(1.5)
    buffer = io.BytesIO()
    figure.savefig(
        buffer, format="png", facecolor="white", bbox_inches="tight", pad_inches=0.3
    )
    return buffer.getvalue()


def _render_table_png_pil() -> bytes:
    """PIL truetype 大字号渲染表格（白底黑字；布局按字号实测自适应，非固定位图）。"""
    from PIL import Image, ImageDraw

    font = _load_large_font()
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    pad_x, pad_y = 24, 20
    # 列宽取该列各单元格文字实测宽 + 两侧内边距；行高取文字实测高 + 上下内边距
    column_widths = [
        int(max(measure.textlength(row[col], font=font) for row in _TABLE_ROWS))
        + 2 * pad_x
        for col in range(len(_TABLE_ROWS[0]))
    ]
    row_heights = []
    for row in _TABLE_ROWS:
        bbox = font.getbbox(row[0])
        row_heights.append((bbox[3] - bbox[1]) + 2 * pad_y)
    width = sum(column_widths) + 2 * _TABLE_BORDER_PX
    height = sum(row_heights) + 2 * _TABLE_BORDER_PX
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    # 外框与网格线
    draw.rectangle([0, 0, width - 1, height - 1], outline="black", width=_TABLE_BORDER_PX)
    x_offset = _TABLE_BORDER_PX
    for column_width in column_widths[:-1]:
        x_offset += column_width
        draw.line([x_offset, 0, x_offset, height - 1], fill="black", width=_TABLE_BORDER_PX)
    y_offset = _TABLE_BORDER_PX
    for row_height in row_heights[:-1]:
        y_offset += row_height
        draw.line([0, y_offset, width - 1, y_offset], fill="black", width=_TABLE_BORDER_PX)
    # 文字逐单元格垂直居中
    cell_top = _TABLE_BORDER_PX
    for row, row_height in zip(_TABLE_ROWS, row_heights):
        cell_left = _TABLE_BORDER_PX
        for text, column_width in zip(row, column_widths):
            bbox = font.getbbox(text)
            text_y = cell_top + (row_height - (bbox[3] - bbox[1])) // 2 - bbox[1]
            draw.text((cell_left + pad_x, text_y), text, font=font, fill="black")
            cell_left += column_width
        cell_top += row_height
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _load_large_font():
    """加载 truetype 大字号字体（fallback 链：matplotlib 自带 DejaVuSans → Helvetica）。"""
    from PIL import ImageFont

    candidates: list[Path] = []
    try:
        import matplotlib

        candidates.append(Path(matplotlib.get_data_path()) / "fonts/ttf/DejaVuSans.ttf")
    except ImportError:
        pass
    candidates.append(Path("/System/Library/Fonts/Helvetica.ttc"))
    tried: list[str] = []
    for path in candidates:
        tried.append(str(path))
        if not path.is_file():
            continue
        try:
            return ImageFont.truetype(str(path), size=_PIL_FONT_SIZE)
        except OSError:  # 字体文件存在但不可解析——按链继续
            continue
    raise RuntimeError(
        "无法加载 truetype 大字体会导致标记值转写歧义（已尝试：" + ", ".join(tried) + "）"
        "——请安装 matplotlib（自带 DejaVuSans.ttf）或在候选链补充可用字体路径"
    )


def _create_turn(base_url: str, query: str, images: list[str] | None) -> str:
    body: dict = {"query": query, "mode": "fast"}
    if images is not None:
        body["images"] = images
    resp = httpx.post(f"{base_url}/api/v1/threads", json=body, timeout=30.0)
    assert resp.status_code == 200, f"建轮失败：{resp.status_code} {resp.text}"
    assert resp.json()["code"] == "0"
    return resp.json()["data"]["turn_id"]


def _collect_stream(base_url: str, turn_id: str) -> tuple[list[dict], float]:
    """SSE 收流至 done；返回 (frames, 首 stage 时延秒——F2 断言与记档源)。"""
    frames: list[dict] = []
    current: dict = {}
    first_stage_at: float | None = None
    started = time.monotonic()
    with httpx.Client(timeout=httpx.Timeout(SSE_ROUND_TIMEOUT_S, connect=5.0)) as client:
        with client.stream("GET", f"{base_url}/api/v1/turns/{turn_id}/events") as resp:
            _assert_stream_headers(resp)
            for line in resp.iter_lines():
                assert time.monotonic() - started < SSE_ROUND_TIMEOUT_S, "SSE 收流超时"
                if line == "":
                    if current:
                        frames.append(current)
                        if current.get("event") == "done":
                            break
                        current = {}
                    continue
                if line.startswith(":"):
                    continue
                field, sep, value = line.partition(": ")
                if field == "id":
                    current["id"] = int(value)
                elif field == "event":
                    current["event"] = value
                    if value == "stage" and first_stage_at is None:
                        first_stage_at = time.monotonic() - started
                elif field == "data":
                    current["data"] = json.loads(value)
    return frames, (first_stage_at if first_stage_at is not None else float("inf"))


def _get_detail(base_url: str, turn_id: str) -> dict:
    resp = httpx.get(f"{base_url}/api/v1/turns/{turn_id}", timeout=15.0)
    assert resp.status_code == 200
    return resp.json()["data"]


def _frame_event_types(frames: list[dict]) -> list[str]:
    return [f.get("event", "") for f in frames]


def test_e2e_vision_round_contract(base_url):
    """有图轮：真模型转写→综合全链（T11——答案含图中标记值 + attached_images 四键 +
    帧序无新事件类型 + 首 stage ≤1s + 时延记档）。"""
    image_url = _synthetic_table_png()
    turn_id = _create_turn(base_url, _QUERY, [image_url])
    frames, first_stage_s = _collect_stream(base_url, turn_id)
    print(f"[vision e2e] turn={turn_id} first_stage={first_stage_s:.2f}s "
          f"frames={len(frames)}")  # 时延记档（交付说明引源）
    # F2：vision 转写不阻塞首 stage（图外前置步骤钉死位置——首 stage 图前发布）
    assert first_stage_s <= FIRST_STAGE_DEADLINE_S, (
        f"附图轮首 stage 时延 {first_stage_s:.2f}s 超过 {FIRST_STAGE_DEADLINE_S}s（F2 违约）"
    )
    # 帧序无新事件类型（§7.4 序列与无图轮同构）
    types = _frame_event_types(frames)
    unknown = [t for t in types if t not in KNOWN_EVENT_TYPES]
    assert not unknown, f"出现契约外新事件类型：{unknown}"
    # fast 主干序（FAST_TRUNK 复用——stage_key 出现序）
    stage_keys = [
        f["data"]["stage_key"] for f in frames
        if f.get("event") == "stage"
    ]
    deduped = list(dict.fromkeys(stage_keys))
    assert deduped == list(FAST_TRUNK), f"stage 主干违规：{deduped}"
    # done 帧：completed 且观测载体齐
    done = next(f for f in frames if f.get("event") == "done")
    assert done["data"]["finish"] == "completed", done["data"]
    # REST 对账（§2.5）：answer 含图中标记值（视觉转写→synthesis 全链吃文字）
    detail = _get_detail(base_url, turn_id)
    assert _TABLE_MARKER_VALUE in (detail.get("answer_md") or ""), (
        f"答案未含图中标记值 {_TABLE_MARKER_VALUE}：{detail.get('answer_md', '')[:300]}"
    )
    # attached_images 四键齐（§2.5 v1.49）
    attached = detail["attached_images"]
    assert len(attached) == 1
    assert set(attached[0]) == {"image_id", "url", "content_type", "size_bytes"}
    assert attached[0]["content_type"] == "image/png"
    # vision 观测键三键（转写成功轮）
    vision = detail["vision"]
    assert set(vision) == {"image_count", "note_chars", "ms"}
    assert vision["image_count"] == 1 and vision["note_chars"] > 0


def test_e2e_no_image_round_g3_baseline(base_url):
    """无图轮 G3 对照：attached_images/vision 零键（键省略逐字节）+ 帧序同构。"""
    turn_id = _create_turn(base_url, "用一句话说明什么是幂等性。", None)
    frames, _first_stage_s = _collect_stream(base_url, turn_id)
    types = _frame_event_types(frames)
    unknown = [t for t in types if t not in KNOWN_EVENT_TYPES]
    assert not unknown, f"出现契约外新事件类型：{unknown}"
    done = next(f for f in frames if f.get("event") == "done")
    assert done["data"]["finish"] in ("completed", "degraded")
    detail = _get_detail(base_url, turn_id)
    assert "attached_images" not in detail  # 无图轮键整体省略
    assert "vision" not in detail  # timing.vision 零键投影面同省略
