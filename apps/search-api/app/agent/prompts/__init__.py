"""提示词解析与渲染（nacos-config.md §1 契约实现——B3 rewrite 起逐键启用）。

三层分工：
- **内置默认**：本目录同名 .txt 文件（键 → 相对路径注册表 BUILTIN_PROMPT_FILES）——
  Nacos 键缺失/资产中心未启动（Studio 直跑、单测环境）时的回落值，不含任何密钥；
- **运行时值**：Nacos prompts dataId 快照（`resolve_prompt` 读 AssetCenter 内存快照，
  非网络 IO；轮内冻结语义由调用方保证——节点每次解析同值，快照热更仅对新轮生效）；
  键缺失时回落内置默认并告警（§1「Nacos 键缺失时回落默认」）；
- **渲染**：Jinja2 子集——仅 `{{var}}` 整体替换；未提供变量 / 模板含未知占位符
  fail-fast（§1「未提供变量渲染报错」）；模板中单花括号 JSON 示例不受影响。

变更纪律（§1 提示词纪律）：改提示词先补 fixture 测试与评测对比再热更上线；内置默认
与 `config_center/defaults.py` PROMPTS_CONFIG 双源同步由 test/unit/test_prompts.py 锁死。
"""

import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config_center import get_asset_center
from app.core.logger import AgentLog

__all__ = [
    "PROMPTS_DATA_ID",
    "PromptRenderError",
    "builtin_prompt_files",
    "load_builtin_prompt",
    "render_prompt",
    "resolve_prompt",
]

PROMPTS_DATA_ID = "ai_search.agent.prompts.json"

#: 内置默认文件注册表（键 = nacos-config §1 契约键；值 = 本目录相对路径）
BUILTIN_PROMPT_FILES: dict[str, str] = {
    "fast.rewrite": "fast/rewrite.txt",
    # v1.33 决策模型题面载体（纯 JSON 无占位符——「未提供变量渲染报错」规则对本键不适用；
    # 消费方为 decision_client.load_questions，不经 render_prompt）
    "fast.decision.questions_json": "fast/decision_questions_json.txt",
    "fast.synthesis": "fast/synthesis.txt",
    "common.type_rules": "common/type_rules.txt",
    "common.citation_rules": "common/citation_rules.txt",
    # B13 输入安全两键（grey 区 LLM 分类 + 拒答话术；占位符集按契约锁死：
    # safety_check = {query, query_lang} / safety_reply = {query_lang}）
    "common.safety_check": "common/safety_check.txt",
    "common.safety_reply": "common/safety_reply.txt",
    # M4 批次 3（v1.55 §1，REQ-025）：附图全量保真转写（vision_service system 角色；
    # 占位符集 {query_lang} 唯一；内容与 defaults.py PROMPTS_CONFIG 种子逐字节一致）
    "common.vision_extract": "common/vision_extract.txt",
    "fast.followups": "fast/followups.txt",
    # REQ-072（v1.63 §1，KB 图片管线批 3）：图片 caption 生成（VLM 兼分类；
    # 消费方=rag/image_text.py KbImageCaptionStage）。占位符集按契约锁死：
    # {image_classes, query_lang, caption_max_chars}；类别定义句经 image_classes
    # 变量注入（四值 + 「不确定归截图」兜底）。
    "kb.image_caption": "kb/image_caption.txt",
    # deep 五键（M2 批次 1 四键骨架终稿 + 批次 4 degraded_writer 增量；占位符集按契约
    # 锁死，文案随批次 2~4 节点打磨）
    "deep.planner": "deep/planner.txt",
    "deep.subagent.system": "deep/subagent_system.txt",
    "deep.reflect": "deep/reflect.txt",
    "deep.report_writer": "deep/report_writer.txt",
    "deep.degraded_writer": "deep/degraded_writer.txt",
    # M6 批次 6（MB4，nacos-config §1 v1.34 三键）：后台抽取管道提示词
    # （extraction_service worker 消费；占位符集按契约锁死：
    # memory.extract = {conversation_block} / memory.consolidate =
    # {candidates_block, similar_block} / memory.profile_update =
    # {profile_max_tokens, profile_block, facts_block}）
    "memory.extract": "memory/extract.txt",
    "memory.consolidate": "memory/consolidate.txt",
    "memory.profile_update": "memory/profile_update.txt",
    # M7 批次 2（REQ-075，nacos-config §1 v1.71/72 四键）：对话内文件生成——
    # script_writer（蒸馏脚本工程师；占位符集 {answer_md, file_kind, guide_block,
    # out_dir} 恒传——fast_file_gen._generate_script 渲染面）+ guide_{kind} 键族
    # （键名=file_gen.guide_<allowed_types 元素>，新类型随白名单热更增键，OQ-74；
    # 纯指引文本零占位符——原样注入 {{guide_block}}；缺某类型键=该类型回落禁用，
    # 节点入口预检 type_not_allowed）
    "file_gen.script_writer": "file_gen/script_writer.txt",
    "file_gen.guide_pdf": "file_gen/guide_pdf.txt",
    "file_gen.guide_docx": "file_gen/guide_docx.txt",
    "file_gen.guide_xlsx": "file_gen/guide_xlsx.txt",
    # travel 批次 2 第二段（v1.77 §1 六键之一——intake 结构化解析；占位符集契约钉死
    # {query, fields_registry, l0_extracted, pending_fields, confidence_floor}，单测
    # 锁死；消费方=nodes/travel_intake.py）
    "travel.intake.parse": "travel/intake_parse.txt",
    # travel 批次 4（钉定书 docs/research/travel-b4-interface-sheet-20261231.md §6.1/
    # §6.2/§九 A 路——expert 五键补值注册 + travel.writer.system 新键注册）：
    # 占位符面单测锁死（test_prompts_travel_experts.py）——expert 四专家=
    # {brief_block}（DynamicPromptMiddleware 轮内快照渲染面）、orchestrator=
    # {brief_block, domains_block}（钉定书 §四 装配钉字）、writer={trip_plan_json,
    # brief_block, conflicts_block, data_sources_block, max_chars}（钉定书 §6.1）；
    # 消费方=travel_orchestrate / travel_experts / travel_middleware / travel_writer
    # （批次 4 B/C/D 路接线）；内置 txt ≡ defaults.py ≡ nacos_init.py 三源 parity。
    "travel.expert.orchestrator": "travel/expert_orchestrator.txt",
    "travel.expert.transport": "travel/expert_transport.txt",
    "travel.expert.hotel": "travel/expert_hotel.txt",
    "travel.expert.attraction": "travel/expert_attraction.txt",
    "travel.expert.dining": "travel/expert_dining.txt",
    "travel.writer.system": "travel/writer_system.txt",
}

_BUILTIN_DIR = Path(__file__).resolve().parent

#: Jinja2 子集占位符（{{var}}；允许两侧空白）
_PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")


class PromptRenderError(ValueError):
    """提示词渲染失败（变量缺失/未知占位符）——配置错误 fail-fast（§1）。"""


def builtin_prompt_files() -> dict[str, str]:
    """内置文件注册表副本（单测/审计用）。"""
    return dict(BUILTIN_PROMPT_FILES)


@lru_cache(maxsize=None)
def load_builtin_prompt(key: str) -> str:
    """读内置默认文件（进程内缓存；文件为打包资产、运行期只读）。"""
    relative = BUILTIN_PROMPT_FILES.get(key)
    if relative is None:
        raise PromptRenderError(f"提示词键无内置默认文件：{key!r}")
    return (_BUILTIN_DIR / relative).read_text(encoding="utf-8")


def resolve_prompt(key: str) -> str:
    """解析提示词：Nacos prompts 快照 → 键缺失/快照不可用回落内置默认。

    资产中心未启动（Studio 直跑/单测环境）属回落预期，静默走内置默认不刷告警；
    快照在但键缺失按 §1 告警（配置面缺键应当被看见）。
    """
    try:
        snapshot = get_asset_center().snapshot(PROMPTS_DATA_ID)
    except Exception:  # noqa: BLE001 —— 回落属预期运行形态（组装层未启动）
        return load_builtin_prompt(key)
    if snapshot is not None:
        prompts = snapshot.payload.get("prompts")
        value = prompts.get(key) if isinstance(prompts, Mapping) else None
        if isinstance(value, str) and value:
            return value
    AgentLog(
        message=f"提示词键缺失（快照不可用或无该键），回落内置默认：{key}",
        graph="prompts",
    ).warning()
    return load_builtin_prompt(key)


def render_prompt(template: str, variables: Mapping[str, str]) -> str:
    """Jinja2 子集渲染：{{var}} 全量替换；缺变量/未知占位符 fail-fast。"""
    found = set(_PLACEHOLDER_RE.findall(template))
    missing = found - set(variables)
    if missing:
        raise PromptRenderError(f"提示词渲染缺少变量：{sorted(missing)}")
    return _PLACEHOLDER_RE.sub(lambda m: str(variables[m.group(1)]), template)


def _unused(value: Any) -> None:  # pragma: no cover —— Any 导入占位（模板渲染边界类型宽松）
    return None

