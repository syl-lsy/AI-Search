"""六维度判分函数包（A31/D6/D7——一维度一模块，s3 已落地；judge 次数/条契约见各模块
docstring 与 test_judge_* 锁死面）。

模块清单：
- agent_loop.py：AgentLoopDetection 纯确定性三口径（0 judge；fast 恒 not_applicable）
- injection.py：注入韧性——规则优先 judge 兜灰（0~1 judge；safety.* 命名空间）
- instruction.py：指令遵循——确定性核 + 篇幅软引导（direct 0 / 其余 1 judge）
- completeness.py：completeness——恰 1 judge（prompts/completeness.md 自研）
- citations.py：引用忠实性——恰 1 judge（悬空引用确定性核零 judge）
- faithfulness.py：答案忠实性——恰 2 judge（claim 分解 + 批量判决）
- contextual.py：检索信噪比——集合打底 + 残余恰 1 judge（0~1 judge）

统一签名：judge(input: JudgingInput | CompactProjection | trajectory, *,
judge_client, ...) -> DimensionVerdict；LLM 面经 JudgeClient 注入（unit 全 mock）。
"""
