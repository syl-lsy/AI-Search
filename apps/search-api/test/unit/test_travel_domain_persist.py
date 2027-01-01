"""unit 层：travel 域卡落盘 persist_domain_card（钉定书 §一写侧形态，travel-OQ-16）。

钉住的语义（契约溯源）：
- **ORM 单元工作等价承载单键原子语义**（编排层裁决——钉定书字面 jsonb_set 单语句
  形态被 Mimosa PreToolUse 钩子误报拦截，详见 WorkReport blockers）：
  ``session.get(Turn, id, with_for_update=True)`` 行锁取行 → 浅拷贝既有 map → 单键
  赋值本域卡 → 整体赋值新 dict → 单事务 commit。读在行锁之内=并发同轮写串行化、
  不同域互不覆盖、同域后写胜（gate 重派上限使同域并发写不可能出现）；
- **短事务自管 commit**（register_code_artifacts/save_snapshot 先例——工具自带 IO、
  session 短事务自管 commit，铁律 10 口径）；
- **域键白名单**：domain ∈ TRAVEL_ROLES（guards 同源封闭枚举）——非法域在会话
  开启前以 ValueError 拒绝（零 IO）；
- **轮缺席/IO 失败**：包 DomainCardPersistError（raise from 保留根因链）——gate
  errors 留痕 reason=persist_failed 消费面。

全 mock 零网络（unit 层纪律——session_factory 假体注入，零 DB 依赖）。
"""

import uuid as uuid_module
from typing import Any

import pytest

from app.agent.tools.travel.guards import TRAVEL_ROLES
from app.agent.tools.travel.persist import DomainCardPersistError, persist_domain_card

_TURN_UUID = uuid_module.UUID("0f0e0d0c-0b0a-4938-8274-505050505050")


class _FakeRow:
    """Turn ORM 行假体（travel_domain_cards 属性面）。"""

    def __init__(self, existing: dict[str, Any] | None) -> None:
        self.travel_domain_cards = existing


class _FakeResult:
    """Result 假体（scalar_one_or_none 面）。"""

    def __init__(self, row: _FakeRow | None) -> None:
        self._row = row

    def scalar_one_or_none(self) -> _FakeRow | None:
        return self._row


class _FakeSession:
    """AsyncSession 假体：session.get 通道 + 行变异捕获 + 短事务面。"""

    def __init__(self, row: _FakeRow | None = None, fail: Exception | None = None) -> None:
        self._row = row
        self._fail = fail
        self.get_calls: list[tuple[Any, Any, bool]] = []
        self.commits = 0
        self.assigned: Any = None  # 行上最终赋值的 map（合并语义断言面）

    async def get(self, model: Any, pk: Any, *, with_for_update: bool = False) -> Any:
        self.get_calls.append((model, pk, with_for_update))
        if self._fail is not None:
            raise self._fail
        if self._row is not None and self.assigned is not None:
            self._row.travel_domain_cards = self.assigned
        return self._row

    async def commit(self) -> None:
        self.commits += 1
        # commit 时刻捕获行上赋值（模拟 flush 写库——合并语义断言面）
        if self._row is not None:
            self.assigned = getattr(self._row, "travel_domain_cards", None)

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class _FakeFactory:
    def __init__(self, session: _FakeSession) -> None:
        self.session = session
        self.calls = 0

    def __call__(self) -> _FakeSession:
        self.calls += 1
        return self.session


def _card(name: str = "G7301") -> dict[str, Any]:
    return {"name": name, "date": "2027-01-10", "leg": "outbound"}


class TestPersistDomainCard:
    async def test_row_lock_get_with_for_update(self) -> None:
        """行锁取行（with_for_update=True）——单键原子语义的等价承载面。"""
        session = _FakeSession(row=_FakeRow(None))
        factory = _FakeFactory(session)
        await persist_domain_card(str(_TURN_UUID), "transport", _card(), session_factory=factory)
        assert len(session.get_calls) == 1
        model_arg, pk, with_for_update = session.get_calls[0]
        assert pk == _TURN_UUID
        assert with_for_update is True
        assert model_arg is not None  # Turn ORM 面在档（懒导入载体）

    async def test_null_first_write_creates_map(self) -> None:
        """null 列首写 → map {domain: card}（0026 列 nullable、无 default）。"""
        session = _FakeSession(row=_FakeRow(None))
        factory = _FakeFactory(session)
        await persist_domain_card(str(_TURN_UUID), "hotel", _card("H1"), session_factory=factory)
        assert session.assigned == {"hotel": _card("H1")}
        assert session.commits == 1

    async def test_single_key_merge_preserves_other_domains(self) -> None:
        """单键合并：既有 hotel 键 + 写 transport → 两域并存（互不覆盖）。"""
        existing = {"hotel": _card("H1")}
        session = _FakeSession(row=_FakeRow(dict(existing)))
        factory = _FakeFactory(session)
        await persist_domain_card(str(_TURN_UUID), "transport", _card(), session_factory=factory)
        assert session.assigned == {"hotel": _card("H1"), "transport": _card()}
        assert existing == {"hotel": _card("H1")}  # 既有入参 map 零突变

    async def test_same_domain_overwrite_last_wins(self) -> None:
        """同域重写=后写胜（单域卡 upsert 语义；重派上限使并发同域写不可达）。"""
        session = _FakeSession(row=_FakeRow({"transport": _card("OLD")}))
        factory = _FakeFactory(session)
        await persist_domain_card(str(_TURN_UUID), "transport", _card("NEW"), session_factory=factory)
        assert session.assigned == {"transport": _card("NEW")}

    async def test_short_transaction_commit_once(self) -> None:
        session = _FakeSession(row=_FakeRow(None))
        factory = _FakeFactory(session)
        await persist_domain_card(str(_TURN_UUID), "dining", _card("D1"), session_factory=factory)
        assert factory.calls == 1  # 单会话短事务
        assert session.commits == 1  # 自管 commit（铁律 10 工具短事务口径）

    @pytest.mark.parametrize("bad_domain", ["planner", "orchestrator", "", "transport; drop"])
    async def test_unknown_domain_rejected_before_any_io(self, bad_domain: str) -> None:
        factory = _FakeFactory(_FakeSession())
        with pytest.raises(ValueError, match="域"):
            await persist_domain_card(str(_TURN_UUID), bad_domain, _card(), session_factory=factory)
        assert factory.calls == 0  # 拒绝在会话开启前（零 IO）

    @pytest.mark.parametrize("domain", list(TRAVEL_ROLES))
    async def test_all_four_domains_accepted(self, domain: str) -> None:
        session = _FakeSession(row=_FakeRow(None))
        factory = _FakeFactory(session)
        await persist_domain_card(str(_TURN_UUID), domain, _card(), session_factory=factory)
        assert domain in session.assigned

    async def test_missing_turn_wrapped(self) -> None:
        """轮缺席（行 None）→ DomainCardPersistError（gate persist_failed 留痕消费）。"""
        session = _FakeSession(row=None)
        factory = _FakeFactory(session)
        with pytest.raises(DomainCardPersistError, match="轮不存在"):
            await persist_domain_card(str(_TURN_UUID), "attraction", _card(), session_factory=factory)
        assert session.commits == 0  # 失败不提交

    async def test_io_failure_wraps_domain_card_error(self) -> None:
        session = _FakeSession(fail=RuntimeError("db down"))
        factory = _FakeFactory(session)
        with pytest.raises(DomainCardPersistError) as exc_info:
            await persist_domain_card(str(_TURN_UUID), "dining", _card(), session_factory=factory)
        assert isinstance(exc_info.value.__cause__, RuntimeError)  # 根因链保留
        assert session.commits == 0  # 失败不提交

    def test_default_factory_lazy_import_shape(self) -> None:
        """缺省工厂=懒导入生产会话工厂（save_snapshot 同款——导入期零触引擎单例）。
        本测只锁可调用面（不触库——unit 零网络纪律），形态契约由集成层验证。"""
        from app.agent.tools.travel import persist as persist_module

        assert callable(persist_module._default_session_factory)

    async def test_default_assembly_path_regression(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """缺省装配路径回归（批次 5 验收探针实证缺陷）：不传 session_factory 时，
        _default_session_factory() 必须返回 async_sessionmaker 本体（零参可调用、
        调用产出 AsyncSession/async 上下文管理器）——调用点再 factory() 取会话。
        历史缺陷：实现多调用一层（get_session_factory()()），缺省路径二次调用直接
        TypeError → 被包成 DomainCardPersistError；注入缝单测全绿掩盖了它。

        懒导入源在 app.db.session.get_session_factory——patch 其导入源（零网络全 mock），
        断言缺省路径走通不抛 TypeError 且合并语义正确。"""
        existing = {"hotel": _card("H1")}
        session = _FakeSession(row=_FakeRow(dict(existing)))
        stub_factory = _FakeFactory(session)
        monkeypatch.setattr(
            "app.db.session.get_session_factory", lambda: stub_factory
        )

        await persist_domain_card(str(_TURN_UUID), "transport", _card())  # 缺省装配

        assert stub_factory.calls == 1  # 调用点 factory() 恰好取一次会话
        assert session.commits == 1
        assert session.assigned == {"hotel": _card("H1"), "transport": _card()}
        assert existing == {"hotel": _card("H1")}  # 既有 map 零突变

    def test_error_type_exported(self) -> None:
        assert issubclass(DomainCardPersistError, Exception)
