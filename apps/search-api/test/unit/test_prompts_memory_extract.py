"""unit 层：memory.extract 元对话排除教形（fixture 断言——种子内容锁面）。

失败模式背景（2026-12-24 教形工单，T2 修复包子项；同批 review 修复轮 P2×4+P3×3）：
用户问「你有哪些记忆」「请描述全部记忆」「我是怎么样的人」时，抽取管道把提问行为
本身存成了用户事实记忆（category=fact、origin=explicit，且每轮被向量检索召回自强
化 usage_count），污染记忆库；助手在应答中逐条复述存量记忆是自强化残留的主路径
（抽取输入为 job 级多轮拼接，复述句按旧教形仍会被抽成候选）。本文件锁死教形要素：
- 元对话排除规则：提问行为、用户对记忆系统的查看/盘点/整理诉求、助手复述均不产出候选；
- 排除收窄（防误伤）：程序类持久指令与用户亲述的稳定事实照常抽取；
- 空抽取纪律（「这段对话」口径，防逐轮误读）与「存 / 不存」对照判例（抽象指代）。

三源口径（统一）：memory.extract 共三源——defaults.py PROMPTS_CONFIG 种子（断言
基准）、scripts/nacos_init.py 逐字投影、app/agent/prompts/memory/extract.txt 内置
文件。defaults ≡ nacos_init 整份 equality 由 test_config_center.py
TestNacosInitScriptParity 兜底；内置文件整面由 test_prompts.py
test_defaults_prompts_match_builtin_files 兜底；本文件按片段断言给出可读定位
（沿 test_prompts.py 惯例），并各留一条三源同步断言。

行为证据边界（P2-4）：本文件只锁文本面（fixture 与种子同批编写，文本锁非行为证
据）；行为证据只能来自热更后的活体探针——元对话三轮应空抽取、亲述事实一轮应非
空——已列入用户 U4 发布动作附注。
"""

import re
from pathlib import Path

from app.agent.prompts import render_prompt
from app.config_center.defaults import PROMPTS_CONFIG

_TEXT = PROMPTS_CONFIG["prompts"]["memory.extract"]


def _load_nacos_init_module():
    """按 test_config_center.TestNacosInitScriptParity 同款方式加载 scripts/nacos_init.py。"""
    import importlib.util

    script_path = Path(__file__).resolve().parents[4] / "scripts" / "nacos_init.py"
    spec = importlib.util.spec_from_file_location("nacos_init_memory_extract_parity", script_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # 脚本有 __main__ 守卫，导入不触发发布
    return module


def test_memory_extract_meta_conversation_exclusion_present() -> None:
    """教形①：元对话排除规则——四类盘点型问句 + 泛化判据 + 三类排除面（P2-1/P2-2）。"""
    assert "元对话排除" in _TEXT
    assert "元对话/盘点型提问" in _TEXT
    # 四类典型元询问问句（字面锚点）
    assert "你有哪些记忆" in _TEXT
    assert "请描述全部记忆" in _TEXT
    assert "我是怎么样的人" in _TEXT
    assert "你还记得什么" in _TEXT
    # 泛化判据（防新问句变体漏网）+ 自身画像例句（P2-2）
    assert "对记忆系统本身或自身画像" in _TEXT
    assert "我给你留下了什么印象" in _TEXT
    # 排除面收窄：查看/盘点/整理诉求（P2-2——收窄防误伤合法程序类记忆）
    assert "查看/盘点/整理诉求" in _TEXT
    assert "需整合历史中的偏好" in _TEXT
    # 助手复述残留路径（P2-1——自强化残留主路径）：复述句同样不产出候选
    assert "助手在应答中转述、盘点、复述已有记忆的内容" in _TEXT
    assert "助手对已有记忆的逐条复述" in _TEXT
    # 排除是无条件的「不产出候选」（非降分通道）
    assert "一律不得产出候选" in _TEXT


def test_memory_extract_true_fact_carve_out_present() -> None:
    """教形②：反例保护——程序类持久指令与用户亲述的稳定事实照常抽取（P2-2 收窄面）。"""
    assert "以后回答请结合我之前的偏好" in _TEXT
    assert "照常抽取" in _TEXT
    assert "关于自身的稳定事实" in _TEXT
    assert "照常抽取入库" in _TEXT
    assert "不豁免真实事实" in _TEXT


def test_memory_extract_empty_extraction_discipline() -> None:
    """教形③：空抽取纪律为 job 级「这段对话」口径，零「本轮」逐轮误读措辞（P2-3）。"""
    assert "这段对话中除元对话外无稳定事实时输出空抽取" in _TEXT
    assert "不得硬凑" in _TEXT
    assert "本轮" not in _TEXT


def test_memory_extract_stored_vs_not_stored_examples_present() -> None:
    """教形④：「存 / 不存」对照判例各≥1（抽象指代；括号形态防字面照抄，P3-③）。"""
    assert "对照判例" in _TEXT
    # 不存示例：对记忆系统的元询问句
    assert "你还记得关于我的哪些内容" in _TEXT
    # 存示例：抽象模板，括号形态（零尖括号）
    assert "我（某项固定的个人情况）" in _TEXT
    assert "<" not in _TEXT


def test_memory_extract_placeholder_set_unchanged() -> None:
    """教形增量不得引入新占位符——占位符集恰为 {conversation_block}。"""
    assert set(re.findall(r"\{\{\s*(\w+)\s*\}\}", _TEXT)) == {"conversation_block"}


def test_memory_extract_schema_carrier_unchanged() -> None:
    """教形增量不得破坏 v1.34 schema 载体面（字段键/枚举串/字段规则句全量在位，P3-①补全）。"""
    assert '"candidates"' in _TEXT
    for key in (
        "kind",
        "text",
        "subject",
        "predicate",
        "object",
        "directive",
        "scope",
        "category",
        "importance",
        "confidence",
        "effective_at",
        "expires_at",
    ):
        assert f'"{key}"' in _TEXT, f"schema 字段键 {key} 不应在教形增量中被破坏"
    assert '"episodic|procedural"' in _TEXT
    assert '"style|source|language|region|interest|fact|other"' in _TEXT
    assert "episodic 必填 subject/predicate/object" in _TEXT
    assert "procedural 必填 directive/scope" in _TEXT
    assert "低于 0.7 门槛即丢" in _TEXT


def test_memory_extract_renders_after_tuning() -> None:
    """教形后模板仍可渲染（Jinja2 子集：{{var}} 替换；单花括号 JSON 示例不受影响）。"""
    rendered = render_prompt(_TEXT, {"conversation_block": "测试对话内容"})
    assert "测试对话内容" in rendered
    assert "元对话排除" in rendered


def test_memory_extract_nacos_init_seed_parity() -> None:
    """三源之二：nacos_init.py 投影同步（可读定位；整份 equality 由 TestNacosInitScriptParity 兜）。"""
    module = _load_nacos_init_module()
    script_text = dict(module.DATA_IDS)["ai_search.agent.prompts.json"]["prompts"]["memory.extract"]
    assert script_text == _TEXT, (
        "memory.extract：nacos_init.py 种子与 defaults.py 漂移——教形变更须两处逐字同步"
    )


def test_memory_extract_builtin_file_parity() -> None:
    """三源之三：内置文件 memory/extract.txt ≡ defaults.py（可读定位；整面由
    test_prompts.test_defaults_prompts_match_builtin_files 兜）。"""
    from app.agent.prompts import load_builtin_prompt

    assert load_builtin_prompt("memory.extract") == _TEXT, (
        "memory.extract：内置文件 memory/extract.txt 与 defaults.py 漂移——教形变更须三源逐字同步"
    )
