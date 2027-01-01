"""unit 层：user_preferences 表 ORM 与 0028 迁移文件结构（travel 批次 5，REQ-079/OQ-14）。

契约锚点（data-model.md §1.25 v1.45/v1.49 逐字；钉定书 travel-b5-interface-sheet-20270101.md
§三 B8——物理迁移号顺延钉注沿 0014 先例）：
- 5 列 DDL：id uuid PK / user_id uuid FK→users.id NOT NULL / pref_key varchar(64) NOT NULL
  / pref_value jsonb NOT NULL / updated_at timestamptz NOT NULL DEFAULT now()；
- UNIQUE(user_id, pref_key) 索引名 uq_user_preferences_user_key（唯一索引而非列级约束
  ——§1.16 turn_feedback 先例）；
- 零 seed 行（运行时用户数据非 init 种子——GET 无行回落缺省不建行，api.md §9.1）；
- 物理迁移号=0028（down_revision='0027'）——契约逻辑名 0027_user_preferences 顺延：
  批次 4 已实占物理 0026（0026_travel_domain_cards），docstring 映射注沿 0014_b22_hitl_gate
  先例（钉定书 §二.1 定案）；
- 存储键常量：pref_key 首键 `travel.intake.ask_continue`（REST 键名 ask_continue_enabled
  ↔存储键 enabled 的映射转换在端点侧，钉定书 §四.4——service 收发存储键形态）。

unit 零网络：只断言 ORM metadata 与迁移源文件结构（import 模块级属性），不触真库。
真库 upgrade→downgrade→upgrade 逐段断言在
test/integration/test_user_preferences_migration.py（requires_db；0027 在位后启用）。
"""

import importlib
import uuid
from pathlib import Path

from sqlalchemy.dialects.postgresql import JSONB

from app.db.base import Base
from app.db.models import UserPreference
from app.db.models.preference import PREF_KEY_ASK_CONTINUE

_MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[2] / "migrations" / "versions"
)


# ---- ORM 契约对齐（data-model.md §1.25 DDL 逐字）----


class TestUserPreferenceOrmContract:
    def test_tablename_and_metadata_registration(self) -> None:
        """表名 user_preferences；已注册进 Base.metadata（alembic check 零漂移面）。"""
        assert UserPreference.__tablename__ == "user_preferences"
        assert UserPreference.__table__ in Base.metadata.tables.values()

    def test_five_columns_ddl_shape(self) -> None:
        """5 列逐字：id PK / user_id FK NOT NULL / pref_key varchar(64) NOT NULL /
        pref_value jsonb NOT NULL / updated_at timestamptz NOT NULL DEFAULT now()。"""
        table = UserPreference.__table__
        assert set(table.columns.keys()) == {
            "id",
            "user_id",
            "pref_key",
            "pref_value",
            "updated_at",
        }
        # 主键 uuid（ORM 客户端 uuid4 承接——全局口径，DDL 无 db 端 default）
        id_col = table.columns["id"]
        assert id_col.primary_key is True
        assert id_col.type.python_type is uuid.UUID

        # user_id：FK→users.id、NOT NULL、无 CASCADE（§1.25 DDL 无 ondelete 子句——
        # 用户行为按 users 表生命周期语义，MVP 单用户 DEFAULT_USER_ID）
        user_col = table.columns["user_id"]
        assert user_col.nullable is False
        fks = list(user_col.foreign_keys)
        assert len(fks) == 1
        assert fks[0].target_fullname == "users.id"

        # pref_key varchar(64) NOT NULL
        key_col = table.columns["pref_key"]
        assert key_col.nullable is False
        assert key_col.type.length == 64

        # pref_value jsonb NOT NULL
        value_col = table.columns["pref_value"]
        assert value_col.nullable is False
        assert isinstance(value_col.type, JSONB)

        # updated_at timestamptz NOT NULL DEFAULT now()
        updated_col = table.columns["updated_at"]
        assert updated_col.nullable is False
        assert updated_col.server_default is not None

    def test_unique_index_user_key(self) -> None:
        """UNIQUE(user_id, pref_key) 索引名 uq_user_preferences_user_key（唯一索引
        而非列级约束——§1.16 turn_feedback 先例）。"""
        table = UserPreference.__table__
        index = next(
            (idx for idx in table.indexes if idx.name == "uq_user_preferences_user_key"),
            None,
        )
        assert index is not None, "缺 uq_user_preferences_user_key 唯一索引"
        assert index.unique is True
        assert [col.name for col in index.columns] == ["user_id", "pref_key"]

    def test_no_other_indexes(self) -> None:
        """除唯一索引外零索引（§1.25 无查询索引登记——GET 按 (user_id, pref_key) 走唯一索引）。"""
        assert len(UserPreference.__table__.indexes) == 1

    def test_storage_key_constant(self) -> None:
        """存储键常量=契约首键 travel.intake.ask_continue（REST 键名↔存储键固定
        转换在端点侧——钉定书 §四.4；值域与 data-model.md §1.25 首键行逐字）。"""
        assert PREF_KEY_ASK_CONTINUE == "travel.intake.ask_continue"


# ---- 0028 迁移文件结构（物理号顺延钉注——钉定书 §二.1 定案）----


class TestMigration0028File:
    def _load_module(self):
        path = _MIGRATIONS_DIR / "0028_user_preferences.py"
        assert path.exists(), "缺迁移文件 0028_user_preferences.py"
        spec = importlib.util.spec_from_file_location("mig_0028_user_preferences", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_revision_chain(self) -> None:
        """revision='0028'、down_revision='0027'（物理链：0026 已被批次 4
        0026_travel_domain_cards 实占——契约逻辑名 0027_user_preferences 顺延）。"""
        module = self._load_module()
        assert module.revision == "0028"
        assert module.down_revision == "0027"

    def test_upgrade_creates_table_and_unique_index(self) -> None:
        """upgrade=建表 + UNIQUE 一体（docstring 映射注沿 0014 先例——存在性断言）。"""
        module = self._load_module()
        doc = module.__doc__ or ""
        assert "0027_user_preferences" in doc, "docstring 缺契约逻辑名映射注（沿 0014 先例）"
        assert "0028" in doc
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "op.create_table" in source, "upgrade 须用声明式 op.create_table"
        assert "uq_user_preferences_user_key" in source
        assert "op.create_index" in source
        # 语义红线：零 seed 行（运行时用户数据非 init 种子——api.md §9.1/data-model §1.25）
        assert "op.execute" not in source, "禁 op.execute 裸 SQL（含 seed 行）"
        assert "INSERT" not in source.upper().replace("INSERTED", ""), "迁移零 seed 行"

    def test_downgrade_drops_table(self) -> None:
        """downgrade=drop 表（偏好数据丢失属可接受回退——GET 回落缺省语义无损）。"""
        source = Path(_MIGRATIONS_DIR / "0028_user_preferences.py").read_text(
            encoding="utf-8"
        )
        assert "op.drop_table" in source
