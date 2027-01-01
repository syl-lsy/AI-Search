"""unit 层：travel 批次 5 双门持久化形状——turn_intakes ORM/迁移链/trip 门常量。

覆盖点（契约锚点见各用例 docstring）：
- TurnIntake ORM 11 列逐字（data-model.md §1.24 DDL :888-904；travel-OQ-9 定案
  新表形态）+ UNIQUE(turn_id)（uq_turn_intakes_turn）+ 超时部分索引
  （idx_turn_intakes_expiry WHERE status='pending' AND expires_at IS NOT NULL
  ——travel-OQ-14 关闭缺省 NULL 行不进扫描判据）；
- 迁移链物理定案（钉定书 §二）：0027_travel_intakes（down_revision='0026'）与
  0028_user_preferences（down_revision='0027'，对面工单 B8 件）两迁移各自独立
  文件、docstring 映射注沿 0014 先例；本件交付 0027、0028 已先行在档；
- trip_approval 门形状常量（data-model.md §1.20 travel 形态 gate_payload
  {schema_version:2, kind:"trip_approval"}；verdict 触发源 budget|transport|
  conflict varchar(12) 容量内；APPROVAL_CHOICES 四值 B22 锚**不动**）。
"""

from pathlib import Path

from app.db.models import TurnIntake
from app.db.models.approval import (
    APPROVAL_CHOICES,
    TRIP_GATE_KIND,
    TRIP_GATE_PAYLOAD_SCHEMA_VERSION,
    TRIP_VERDICT_SOURCES,
)

_MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[2] / "app" / "db" / "models" / ".." / ".." / ".." / "migrations" / "versions"
).resolve()


# ---- TurnIntake ORM 11 列逐字（data-model.md §1.24）----


def test_turn_intake_column_shapes() -> None:
    columns = set(TurnIntake.__table__.columns.keys())
    assert columns == {
        "id",
        "turn_id",
        "status",
        "intent",
        "brief",
        "missing_fields",
        "overrides",
        "requested_at",
        "expires_at",
        "resolved_at",
        "inherited_from_turn_id",
    }
    table = TurnIntake.__table__
    # 列宽/形态锚（§1.24 DDL 逐字）：status varchar(16) 五态 / intent varchar(20)
    # （correction_ambiguous 恰满）/ turn_id NOT NULL / brief·missing_fields NOT NULL
    assert table.c.status.type.length == 16
    assert table.c.intent.type.length == 20
    assert table.c.turn_id.nullable is False
    assert table.c.brief.nullable is False
    assert table.c.missing_fields.nullable is False
    assert table.c.overrides.nullable is True
    assert table.c.expires_at.nullable is True
    assert table.c.inherited_from_turn_id.nullable is True
    # FK→turns.id ON DELETE CASCADE（线程删除级联，§1.2 链经 turns）
    fk = next(fk for fk in table.c.turn_id.foreign_keys)
    assert fk.column.table.name == "turns"
    assert fk.ondelete == "CASCADE"
    # inherited_from_turn_id 无 FK（审计串联语义非生命周期从属，§1.24 逐字）
    assert not table.c.inherited_from_turn_id.foreign_keys


def test_turn_intake_indexes() -> None:
    indexes = {idx.name: idx for idx in TurnIntake.__table__.indexes}
    # UNIQUE(turn_id)：一轮一行（K7——复检回转 UPDATE 既有行禁 INSERT）
    assert "uq_turn_intakes_turn" in indexes
    assert indexes["uq_turn_intakes_turn"].unique is True
    # 超时部分索引：WHERE status='pending' AND expires_at IS NOT NULL（OQ-14——
    # 关闭缺省 NULL 行结构性不进扫描判据）
    assert "idx_turn_intakes_expiry" in indexes
    from sqlalchemy.schema import CreateIndex
    from sqlalchemy.dialects import postgresql as _pg

    ddl_text = str(
        CreateIndex(indexes["idx_turn_intakes_expiry"]).compile(
            dialect=_pg.dialect()
        )
    )
    assert "pending" in ddl_text and "expires_at" in ddl_text


def test_turn_intake_status_domain_and_default() -> None:
    """§1.24 status 五态 + 行缺省 pending（server_default）。"""
    from app.db.models.intake import INTAKE_STATUSES

    assert INTAKE_STATUSES == (
        "pending",
        "answered",
        "assisted",
        "passthrough",
        "canceled",
    )
    default = TurnIntake.__table__.c.status.server_default
    assert default is not None and "pending" in str(default.arg)


# ---- 迁移链物理定案（钉定书 §二：0027/0028 两迁移各自独立文件同批交付）----


def test_migration_0027_travel_intakes_in_place() -> None:
    path = _MIGRATIONS_DIR / "0027_travel_intakes.py"
    assert path.exists(), "0027_travel_intakes.py 须在档（双实证：链尾 0026→0027）"
    source = path.read_text(encoding="utf-8")
    assert "revision: str = '0027'" in source
    assert "down_revision" in source and "'0026'" in source
    # docstring 映射注沿 0014 先例（逻辑名→物理号）
    assert "0026_travel_intakes" in source
    # op.* 常量字面量（零 SQL 文本拼接铁律）
    assert "op.create_table" in source
    assert "op.create_index" in source


def test_migration_0028_user_preferences_chain_link() -> None:
    """0028（对面工单 B8 件先行在档）down_revision='0027' 对接本件 0027。"""
    path = _MIGRATIONS_DIR / "0028_user_preferences.py"
    assert path.exists()
    source = path.read_text(encoding="utf-8")
    assert "revision: str = '0028'" in source
    assert "down_revision" in source and "'0027'" in source


# ---- trip_approval 门形状常量（data-model.md §1.20 travel 形态 / api.md §2.13）----


def test_trip_gate_payload_constants() -> None:
    """R30 分派锚：schema_version=2 + kind 判别键；v1 常量不冲突（K5）。"""
    assert TRIP_GATE_PAYLOAD_SCHEMA_VERSION == 2
    assert TRIP_GATE_KIND == "trip_approval"


def test_trip_verdict_sources_within_varchar12() -> None:
    """verdict 列存触发源 budget|transport|conflict——varchar(12) 容量内。"""
    assert TRIP_VERDICT_SOURCES == ("budget", "transport", "conflict")
    assert all(len(source) <= 12 for source in TRIP_VERDICT_SOURCES)


def test_b22_choices_untouched() -> None:
    """K6：APPROVAL_CHOICES 四值常量不动——B22 KB 门轮值域锚逐字节。"""
    assert APPROVAL_CHOICES == ("kb_only", "web_only", "both", "custom")
