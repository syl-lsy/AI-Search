# tools/travel — travel 模式工具通道（和风 / 高德 / 飞猪）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../../../AGENTS.md](../../../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `toolkit.py` | 工具发放工厂 `build_travel_tools(role, spec, ...)`（四专家唯一入口） |
| `guards.py` | 护栏五件：超时/退避/熔断/调用上限（`ToolCallBudget`）/角色白名单 |
| `qweather.py` | 和风天气 REST 单通道件（天气主通道） |
| `amap.py` | 高德 MCP 客户端（`acquire_tool_family("amap")`，三用途包装工具） |
| `fliggy.py` | 飞猪薄 stdio MCP wrapper（桥接 flyai-cli，双层 spawn） |
| `persist.py` | 域卡落盘 `persist_domain_card(turn_id, domain, card)`（钉定书 §一写侧——turns.travel_domain_cards jsonb；ORM 单元工作形态：`session.get(with_for_update=True)` 行锁 + 单键合并 + 单事务，等价承载「并发写零读改写竞争」；TravelExpertGate 落盘即持久化消费面） |

## 硬规则
1. 本目录系 `feature/travel-agent` 分支活跃开发面；契约见 nacos-config §2/§3 travel 节与 ADR-026，`spec.travel.enabled` 缺省 false（翻键=用户动作）。
2. 降级链代码固定、不设热更键：天气 和风→高德→web_search→「未验证」；飞猪失败→web_search。
3. 每工具每专家轮内调用上限消费 `spec.travel.tool_limits`（无键=不限）；越权工具“根本不发放”，二次拒绝仅兜底。
4. 密钥/地址只从 `.env` 或 env 指针读，禁止硬编码（和风禁止 devapi 回落）；异常文本经脱敏函数（高德 key 在 URL query，先掩码后截断）。
5. 新增通道/工具补单测（`test_travel_*.py`），熔断/指纹复用 registry 口径。
