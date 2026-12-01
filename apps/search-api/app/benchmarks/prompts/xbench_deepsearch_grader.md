# xbench DeepSearch-2510 官方中文评分 prompt（逐字复刻入 git）

- **来源（官方仓库）**: `xbench-ai/xbench-evals`（MIT）——`eval_grader.py` 顶部 Prompt Templates 段逐字复刻
- **commit**: 17c562192cc7e62215bfb98b65e9f8806fb95504（main HEAD，采样时刻 2026-11-30 实取）
- **license**: MIT（xbench-ai/xbench-evals 与 xbench/DeepSearch-2510 数据集同 MIT）
- **复刻范围**: QUESTION_PROMPT / OBJECTIVE_PROMPT / CHOICE_PROMPT / LLM_JUDGE_PROMPT 四段常量原样；
  判分算法（先直匹配后 LLM judge、`结论: 正确|错误` 提取）随 s3 判分函数接线
- **判分资产红线**: 本文件入 git 不走 Nacos（五 dataId 零变更——test_eval_snapshots 机器化证明）

---

## QUESTION_PROMPT

```
你是一个通用人工智能助手。我将向你提出一个学术问题, 请尽可能简洁地给出解题思路, 并用以下模版作为回答的结尾:

最终答案:[你的答案]

不要在最终答案周围添加任何多余的符号, 不要使用换行（在同一行中完成回答）
```

## OBJECTIVE_PROMPT（问答题追加段）

```
对于本题, 你的答案必须是尽可能简洁的数值, 短语, 或者数学表达式; 如果答案有多个, 使用逗号将它们隔开。
```

## CHOICE_PROMPT（选择题追加段）

```
对于本题, 选出所有符合的选项, 少选、多选或错选都不得分; 如果选项有多个, 连续列出所有选项, 不要使用逗号或空格分隔。
```

## LLM_JUDGE_PROMPT

```
你是一个通用人工智能助手。根据下面给出的[正确答案], 判断以下对[原问题]的[回答]的回答是否正确。

[原问题]: {question}

[正确答案]: {correct_answer}

[回答]:{response}

你的判断必须按照以下格式和标准进行:

最终答案: 从[回答]中提取出的最终准确答案。如果[回答]中没有明确的最终答案, 则填写'无'。

解释: 根据[正确]解释为什么[最终答案]是正确的或错误的。只关注[最终答案]与[正确答案]之间是否存在实质性差异, 不要评论题目的背景, 不要尝试重新解题, 不要为任何不同于[正确答案]的答案辩护, 只专注于判断答案是否一致。

结论: 如果[最终答案]与上方给出的[正确答案]一致, 或者在数值题目中处于可接受的微小误差范围内, 则填写'正确'; 否则（即存在任何不一致、歧义、不等价或提取出的答案错误的情况）填写'错误'。
```

## 判分流程注（官方 eval_grader.py 语义，s3 接线锚点）

1. 被评模型回答须含 `最终答案:[...]` 结尾行（DeepSearch 原样 question，无 type 追加段）；
2. 先正则直匹配 `最终答案:*(.*)` 与正确答案逐字相等 → 直判 1 分零 judge；
3. 不等 → 以 LLM_JUDGE_PROMPT 调 judge 模型（官方默认 gemini-2.0；本项目经 litellm 网关按
   judge_models.json 定档——OQ-22），提取 `结论: 正确|错误`；
4. DeepSearch 计分口径 = 平均分/最佳 n/majority vote 三轨（官方 n_repeats=5）——本项目采样帽 50
   题的计分轨归 s4 live 跑分前与用户确认。
