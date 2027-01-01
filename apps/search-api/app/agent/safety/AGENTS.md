# safety — 输入安全检测件 + 内容侧护栏（纯函数优先，单测全 mock 零网络）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../../AGENTS.md](../../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `config.py` | Agent Spec `safety` 节 → `SafetyConfig`；`load_content_guard_config` → `ContentGuardConfig`（url_guard / injection_filter 两子节） |
| `lexicon.py` | 词表硬命中 + grey 规则扫描（Layer 1 代码层直拦，纯函数） |
| `sanitizer.py` | PII 检测与脱敏（mobile/id_card/bank_card/email，含校验位与归一化变体） |
| `reply.py` | 类别化拒答话术生成（light 模型可注入，模板段文本兜底） |
| `url_guard.py` | SSRF 防护 URL 校验器（scheme/私网/元数据/保留主机名/DNS，注入式 resolver） |
| `injection.py` | 网页内容提示注入特征过滤（归一化匹配，Scan 零 payload 回显） |
| `content_guard.py` | 内容侧护栏接线面（async 包络 + 候选/报告/图片过滤 + errors[] 留痕） |

## 硬规则
1. 三层各司其职：输入链（safety_check 节点，`safety.enabled` 门控，fail-open 直通）／内容侧护栏（`content_guard` 消费面：fast 搜索摘要、deep 读页、子代理报告、图片收口）／护栏原语（url_guard + injection）。
2. **代码硬底线不可被配置削弱**：injection 匹配集 = 内置种子 ∪ Nacos patterns（Nacos 削不掉种子）；url_guard 的 scheme/私网/元数据判定为代码常量，`blocked_hosts` 只能加强；`url_guard.enabled`/`injection_filter.enabled` 为严格布尔 kill switch。
3. 内容侧护栏与 `safety.enabled` **解耦**；缺子节回落 `config_center/defaults.py` 种子（=部署即启用，单一事实源）。
4. 告警/留痕纪律：`AgentLog.warning` 只记 rule_id/host/字符数——零 payload 原文、零完整 URL；`errors[]` reason ∈ {url_rejected, injection_blocked}，不触碰 `degraded`。
5. 失败语义 fail-open（安全扫描故障不挡检索）：包络超预算放行 + 告警一次；url_guard 的 DNS 超时类拒（fail-closed），其他基础设施异常放行。拒答/取消经 `ContentRejectedError`、`TurnCanceledSignal` 显式传播。
6. 纯函数零 IO：DNS 经注入式 resolver（`DEFAULT_RESOLVER` 测试缝）；单测零网络（`test_safety.py`、`test_safety_check.py`、`test_content_guard.py` 等）。
7. 顺序锁：护栏过滤必须先于 `<external_content>` 转义包裹。
