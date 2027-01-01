# utils — 服务级通用纯函数与上游适配补丁（agent/rag 共用的下层工具）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `history_recall.py` | 历史装配第二通道 `history_recall` 的结构感知截断配方（纯函数，零 DB/LLM） |
| `reasoning_chat_model.py` | `ReasoningChatModel`：让 GLM/DeepSeek 的 `reasoning_content` 穿透 langchain-openai（覆写上游私有 API，注册 `openai_reasoning` provider） |
| `webhook_signature.py` | Langfuse webhook 签名校验（`x-langfuse-signature`，HMAC-SHA256 常量时间比较，时间窗 ±300s，只回布尔） |

## 硬规则
1. 本目录是下层工具，被 `agent/`、`rag/` 消费；**不得反向 import** `agent/`、`services/` 等上层模块。
2. `reasoning_chat_model.py` 覆写 `langchain-openai` 私有 API，属版本锁定护栏面（R8/R16）：`langchain-openai==1.7.4` 锁定，**升级前必须先跑 `test/unit/test_reasoning_chat_model.py`**（invoke/stream + 出站 payload 收敛 + 签名哨兵）。
3. `history_recall.py` 纯函数边界：输入时间正序 `(question, answer_md)`，零 DB/零 LLM/零全局态；阈值与 SQL 纳入口径由调用方（TurnRunner）保证。
4. `webhook_signature.py` 只验签不解析 payload，调用方必须**先验签、后解析 JSON**；败因由端点层收敛同码，本工具不泄露。
