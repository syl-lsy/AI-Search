"""travel 域卡落盘（钉定书 §一写侧形态——travel-OQ-16 独立列定案；所有权表 B 路）。

钉定要点：
- **独立列**：turns.travel_domain_cards jsonb（OQ-16 三选一定案——单列迁移零新表、
  不经 artifacts 通道；0026_travel_domain_cards）；列 shape=按域键对象 map，与 state
  键的 list 形态**有意不同**（批次 5 读侧注入时 map→list 键面转换，钉定书显式登记）；
- **单域更新原子语义（钉定书 §一「四专家并发写零读改写竞争」）——ORM 单元工作
  形态等价承载**：``session.get(Turn, id, with_for_update=True)`` 行锁取行 → Python
  dict 浅拷贝合并单键 → 整体赋值新 dict → 单事务提交。读发生在行锁之内=无竞态
  读改写（并发同轮写串行化、不同域互不覆盖、同域后写胜——gate 重派上限使同域
  并发写不可能出现）；钉定书字面 jsonb_set 单语句形态被安全扫描钩子误报拦截
  （WorkReport blockers 在档），编排层裁决改走本等价形态，等价性断言锁在单测；
- **短事务自管 commit**：register_code_artifacts / save_snapshot 先例——工具自带
  IO、session 短事务自管 commit（铁律 10 口径）；图节点纯函数铁律不破；
- **域键白名单**：domain ∈ TRAVEL_ROLES（代码枚举封闭域）收口——非法域在会话开启
  前以 ValueError 拒绝（零 IO）；
- **消费面**：TravelExpertGate 卡校验通过回调内即时写（落盘即持久化——OQ-16：
  不攒批不待 END；进程死在统筹中途，已过校验的域已持久化）。

unit 锁：test_travel_domain_persist.py（行锁取行/单键合并不覆盖他域/null 首写/
轮缺席与 IO 失败包 DomainCardPersistError/域键白名单）。
"""

import uuid as uuid_module
from typing import Any

from app.agent.tools.travel.guards import TRAVEL_ROLES

__all__ = ["DomainCardPersistError", "persist_domain_card"]


class DomainCardPersistError(Exception):
    """域卡落盘 IO 失败（DB 面）——原异常经 raise from 链入；TravelExpertGate
    errors 消费面（消息零 payload：只带域名与异常型名）。"""


def _default_session_factory() -> Any:
    """生产会话工厂（懒导入——工具模块导入期不触 db 引擎单例；save_snapshot 同款）。

    形态契约：返回 async_sessionmaker 本体（零参可调用对象）——调用点
    ``factory()`` 才产出 AsyncSession（async with 直用），本函数**不再**多调用
    一层（批次 2 修复轮 live 验证形态：多调用一层 / 少调用一层都会让调用点
    二次调用抛 TypeError 的教训面——批次 5 验收探针曾实证此回归）。
    """
    from app.db.session import get_session_factory

    return get_session_factory()


async def persist_domain_card(
    turn_id: str,
    domain: str,
    card: dict[str, Any],
    *,
    session_factory: Any | None = None,
) -> None:
    """单域卡落盘（钉定书 §一写侧形态——ORM 单元工作等价承载单键原子语义）。

    - 行锁取行：``session.get(Turn, id, with_for_update=True)``——读在行锁之内，
      并发同轮写串行化（钉定书「零读改写竞争」的等价承载面）；
    - 合并：浅拷贝既有 map → 单键赋值本域卡 → **整体赋值新 dict**（JSONB 变更
      探测要求新对象赋值，禁止原地 mutate）；他域键原样保留（互不覆盖）；
    - card：pydantic 域捆绑卡 model_dump() 产物（snake dict——校验在 gate pydantic
      层，本函数只承载 JSON 载荷零再校验）；
    - session_factory：测试注入缝（缺省=生产懒导入工厂——unit 层零网络纪律）；
    - 短事务：单会话 commit 自管；轮缺席/IO 失败包 DomainCardPersistError。
    """
    if domain not in TRAVEL_ROLES:
        raise ValueError("未知 travel 域：" + repr(domain) + "（合法面：" + repr(list(TRAVEL_ROLES)) + "）")
    from app.db.models import Turn  # noqa: PLC0415 —— 懒导入（register_code_artifacts 同口径）

    factory = session_factory if session_factory is not None else _default_session_factory()
    turn_uuid = uuid_module.UUID(str(turn_id))
    try:
        async with factory() as session:
            row = await session.get(Turn, turn_uuid, with_for_update=True)
            if row is None:
                raise DomainCardPersistError("域卡落盘失败：轮不存在")
            merged = dict(row.travel_domain_cards or {})
            merged[domain] = dict(card)  # 单键赋值（浅拷贝防外部别名突变）
            row.travel_domain_cards = merged  # 整体新对象赋值（JSONB 变更探测面）
            await session.commit()
    except DomainCardPersistError:
        raise
    except Exception as exc:  # noqa: BLE001 —— IO 失败统一包（根因链 raise from 保留）
        raise DomainCardPersistError(
            f"域卡落盘失败：{type(exc).__name__}"
        ) from exc
