"""e2e：管理面 P0 只读三端点真 HTTP 契约（memory-api.md §4.3/§4.4/§4.10 + §4.2
settings 对齐核验；真服务子进程 :18000，真测试库）。

与 integration 文件分工：integration 覆盖 service 真库流全矩阵（真 store 假嵌入），
本层压「真 HTTP + 真服务进程 + 真 langgraph store 行」的端点装配链。store 行直种：
SQL 全参数绑定（%s 占位符）+ 内联单行完整语句字面量（零拼接零 f-string 零变量传
递）。prefix 序列化形态 = 点连 tuple（langgraph _namespace_to_text 同源）。q 语义
检索通道不进本层（嵌入走网关真链——归 integration 假嵌入面与 M5 退出批 live 面）。

断言纪律：REST 契约面（状态码/信封/data 键/投影 MemoryItem 17 键 face），不比对
message 文案细节（integration 已锁中文措辞）。e2e 数据自清理：每用例 finally 删本
文件种下的 store 行（prefix 定界）+ settings 行还原缺省（脏状态不跨用例残留）。

P1 端点红线（本批零触碰）：POST/PATCH/DELETE items、clear、export、PUT profile、
extraction jobs 族、restore、conflicts 族——路由面不存在（405/404 纯框架形态，
非 404001 业务形态）——批次 5 落地 P1 面后本用例翻改。
"""
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import psycopg2

from test.e2e.conftest import BASE_URL

# namespace prefix 序列化形态 = 点连 tuple（langgraph _namespace_to_text 同源）——
# 纯字面常量（UUID 取自 HITL e2e 先例的默认用户，零用户输入零 SQL 拼接）
_SEED_USER_ID = "00000000-0000-4000-8000-000000000001"
_OTHER_USER_ID = "00000000-0000-4000-8000-000000000042"
_MEM_PREFIX = "users.00000000-0000-4000-8000-000000000001.memories"
_OTHER_PREFIX = "users.00000000-0000-4000-8000-000000000042.memories"
_PROFILE_PREFIX = "users.00000000-0000-4000-8000-000000000001.profile"

_ITEM_KEYS = {
    "memory_id",
    "text",
    "category",
    "origin",
    "confidence",
    "importance",
    "score_eff",
    "validity",
    "superseded_by",
    "thread_id",
    "turn_id",
    "effective_at",
    "expires_at",
    "usage_count",
    "last_accessed_at",
    "created_at",
    "updated_at",
}


def _connect() -> Any:
    """真测试库连接（e2e conftest 强注入的 DB_ 组读 os.environ；密钥不打印）。"""
    host = os.environ["DB_HOST"]
    port = int(os.environ["DB_PORT"])
    user = os.environ["DB_USER"]
    password = os.environ["DB_PASSWORD"]
    dbname = os.environ["DB_NAME"]
    return psycopg2.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        dbname=dbname,
        connect_timeout=5,
        options="-c search_path=langgraph,public",
    )


def _seed_store_row(cursor: Any, prefix: str, key: str, value: dict[str, Any], at: datetime) -> None:
    """store 行直种：内联单行 SQL 字面量 + %s 参数元组（零拼接零 f-string）。"""
    cursor.execute(
        "INSERT INTO langgraph.store (prefix, key, value, created_at, updated_at) VALUES (%s, %s, %s::jsonb, %s, %s)",
        (prefix, key, json.dumps(value, ensure_ascii=False), at, at),
    )


def _delete_prefix(cursor: Any, prefix: str) -> None:
    """prefix 定界清场（参数绑定；prefix 是模块字面常量非用户输入）。"""
    cursor.execute("DELETE FROM langgraph.store WHERE prefix = %s", (prefix,))


def _restore_settings_defaults() -> None:
    """settings 行还原缺省（true/true/false）——脏状态不跨用例残留（参数绑定）。"""
    conn = _connect()
    conn.autocommit = False
    with conn.cursor() as cursor:
        cursor.execute(
            "UPDATE user_memory_settings SET memory_enabled = %s, implicit_learning_enabled = %s, profile_enabled = %s WHERE user_id = %s",
            (True, True, False, _SEED_USER_ID),
        )
    conn.commit()
    conn.close()


def _mem_value(text: str, *, category: str = "style", validity: str = "current") -> dict[str, Any]:
    """种子 value（§3.2 形态：user_manual 无来源列——schema 门一致性）。"""
    return {
        "text": text,
        "category": category,
        "origin": "user_manual",
        "confidence": 1.0,
        "importance": 1.0,
        "validity": validity,
        "usage_count": 0,
    }


def _setup() -> tuple[Any, Any]:
    """用例级种子基建：清场 + settings 还原缺省，返回 (conn, cursor)。"""
    conn = _connect()
    conn.autocommit = False
    cursor = conn.cursor()
    for prefix in (_MEM_PREFIX, _OTHER_PREFIX, _PROFILE_PREFIX):
        _delete_prefix(cursor, prefix)
    _restore_settings_defaults()
    return conn, cursor


def _teardown(conn: Any) -> None:
    """收尾清场：未提交回滚 → 删种子 prefix → 提交 → settings 还原缺省。"""
    try:
        conn.rollback()
        with conn.cursor() as cursor:
            for prefix in (_MEM_PREFIX, _OTHER_PREFIX, _PROFILE_PREFIX):
                _delete_prefix(cursor, prefix)
        conn.commit()
    finally:
        conn.close()
        _restore_settings_defaults()


# ---- §4.2 settings（GET 缺省 face / PUT 回读 / 校验面 400001） ----


def test_settings_get_put_roundtrip_and_validation() -> None:
    conn, _cursor = _setup()
    try:
        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            resp = client.get("/api/v1/memory/settings")
            assert resp.status_code == 200
            body = resp.json()
            assert body["code"] == "0" and body["message"] == "ok"
            assert body["data"]["memory_enabled"] is True
            assert body["data"]["implicit_learning_enabled"] is True
            assert body["data"]["profile_enabled"] is False  # 画像默认关（REQ-068）
            assert body["data"]["updated_at"] is not None

            resp = client.put("/api/v1/memory/settings", json={"profile_enabled": True})
            assert resp.status_code == 200
            assert resp.json()["data"]["profile_enabled"] is True
            resp = client.get("/api/v1/memory/settings")
            assert resp.json()["data"]["profile_enabled"] is True  # 回读持久化
    finally:
        _teardown(conn)


def test_settings_put_error_faces() -> None:
    conn, _cursor = _setup()
    try:
        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            resp = client.put("/api/v1/memory/settings", json={})
            assert resp.status_code == 400
            assert resp.json()["code"] == "400001"
            for bad in ({"memory_enabled": "yes"}, {"implicit_learning_enabled": 1},
                        {"profile_enabled": "true"}):
                resp = client.put("/api/v1/memory/settings", json=bad)
                assert resp.status_code == 400, bad
                assert resp.json()["code"] == "400001", bad
    finally:
        _teardown(conn)


# ---- §4.3 列表（信封 / 17 键 face / 排序 / 分页 / 过滤 / validity 形态） ----


def test_items_list_contract_face_pagination_filters() -> None:
    conn, cursor = _setup()
    try:
        now = datetime.now(timezone.utc)
        seeds = [
            ("e2e 偏好简洁排版", "style"),
            ("e2e 偏好官方文档", "source"),
            ("e2e 部署环境 mac", "fact"),
        ]
        for i, (text, category) in enumerate(seeds):
            key = str(uuid.uuid4())
            _seed_store_row(cursor, _MEM_PREFIX, key,
                            _mem_value(text, category=category),
                            now - timedelta(seconds=10 - i))
        superseded_key = str(uuid.uuid4())
        _seed_store_row(cursor, _MEM_PREFIX, superseded_key,
                        _mem_value("e2e 旧偏好已取代", validity="superseded"),
                        now - timedelta(seconds=1))
        conn.commit()

        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            resp = client.get("/api/v1/memory/items")
            assert resp.status_code == 200
            body = resp.json()
            assert body["code"] == "0" and body["message"] == "ok"
            assert set(body["data"].keys()) == {"total", "items"}
            assert body["data"]["total"] == 3  # 缺省 current 过滤 superseded
            items = body["data"]["items"]
            assert [i["text"] for i in items] == [
                "e2e 部署环境 mac", "e2e 偏好官方文档", "e2e 偏好简洁排版"]  # updated_at desc
            assert all(set(i.keys()) == _ITEM_KEYS for i in items)
            assert all(i["score_eff"] is None for i in items)  # 列表投影恒 null

            # 分页切片（limit 帽内）
            resp = client.get("/api/v1/memory/items", params={"limit": 2, "offset": 1})
            body = resp.json()
            assert body["data"]["total"] == 3
            assert [i["text"] for i in body["data"]["items"]] == [
                "e2e 偏好官方文档", "e2e 偏好简洁排版"]

            # category 过滤
            resp = client.get("/api/v1/memory/items", params={"category": "source"})
            body = resp.json()
            assert body["data"]["total"] == 1
            assert body["data"]["items"][0]["category"] == "source"

            # validity=all（store 全态）与 validity=archived（本层零归档行=空页形态）
            resp = client.get("/api/v1/memory/items", params={"validity": "all"})
            assert resp.json()["data"]["total"] == 4
            resp = client.get("/api/v1/memory/items", params={"validity": "archived"})
            body = resp.json()
            assert body["data"] == {"total": 0, "items": []}

            # 校验面：limit 帽（api.md §0 家族约定默认 50 上限 200）与枚举越界 400001
            for bad in ({"limit": 201}, {"limit": 0}, {"offset": -1},
                        {"category": "bogus"}, {"validity": "bogus"}):
                resp = client.get("/api/v1/memory/items", params=bad)
                assert resp.status_code == 400, bad
                assert resp.json()["code"] == "400001", bad
            resp = client.get("/api/v1/memory/items", params={"limit": 200})
            assert resp.status_code == 200  # 上限边界值合法
    finally:
        _teardown(conn)


# ---- §4.4 单条（200 face / 不存在 / 跨用户一律 404001） ----


def test_items_detail_and_cross_user_404001() -> None:
    conn, cursor = _setup()
    try:
        now = datetime.now(timezone.utc)
        key = str(uuid.uuid4())
        _seed_store_row(cursor, _MEM_PREFIX, key, _mem_value("e2e 单条目"), now)
        other_key = str(uuid.uuid4())
        _seed_store_row(cursor, _OTHER_PREFIX, other_key, _mem_value("e2e 他人条目"), now)
        conn.commit()

        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            resp = client.get(f"/api/v1/memory/items/{key}")
            assert resp.status_code == 200
            body = resp.json()
            assert body["code"] == "0"
            assert body["data"]["memory_id"] == key
            assert body["data"]["text"] == "e2e 单条目"
            assert set(body["data"].keys()) == _ITEM_KEYS

            # 不存在与跨用户一律 404001（不泄漏存在性）
            for probe in (other_key, str(uuid.uuid4())):
                resp = client.get(f"/api/v1/memory/items/{probe}")
                assert resp.status_code == 404, probe
                assert resp.json()["code"] == "404001", probe

            # 跨用户条目不入默认用户列表
            resp = client.get("/api/v1/memory/items", params={"validity": "all"})
            ids = {i["memory_id"] for i in resp.json()["data"]["items"]}
            assert other_key not in ids
    finally:
        _teardown(conn)


# ---- §4.10 profile（空文档占位 / 既有文档；读端点零开关门控） ----


def test_profile_get_placeholder_and_existing_doc() -> None:
    conn, cursor = _setup()
    try:
        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            # profile_enabled 缺省 false（REQ-068 L2 opt-in）——GET 照常、空文档占位
            resp = client.get("/api/v1/memory/profile")
            assert resp.status_code == 200
            body = resp.json()
            assert body["code"] == "0"
            assert body["data"] == {"markdown": "", "updated_at": None}

            now = datetime.now(timezone.utc)
            _seed_store_row(
                cursor, _PROFILE_PREFIX, "main",
                {"kind": "profile", "markdown": "e2e 画像内容",
                 "updated_at": now.isoformat()},
                now,
            )
            conn.commit()
            resp = client.get("/api/v1/memory/profile")
            assert resp.status_code == 200
            body = resp.json()
            assert body["data"]["markdown"] == "e2e 画像内容"
            assert body["data"]["updated_at"] is not None
    finally:
        _teardown(conn)


# ---- P1 端点红线（本批零触碰——路由面不存在，框架 405/404 形态） ----


def test_p1_endpoints_not_served() -> None:
    with httpx.Client(base_url=BASE_URL, timeout=30) as client:
        # 路径存在但方法未注册 → 405（GET items / GET profile 已注册）
        assert client.post("/api/v1/memory/items", json={"text": "x"}).status_code == 405
        assert client.patch(
            "/api/v1/memory/items/00000000-0000-4000-8000-000000000001",
            json={"text": "x"},
        ).status_code == 405
        assert client.delete(
            "/api/v1/memory/items/00000000-0000-4000-8000-000000000001"
        ).status_code == 405
        assert client.put(
            "/api/v1/memory/profile", json={"markdown": "x"}
        ).status_code == 405
        # restore 路径整体无路由 → 404
        assert client.post(
            "/api/v1/memory/items/00000000-0000-4000-8000-000000000001/restore"
        ).status_code == 404
        # clear/export/extraction jobs/conflicts 族本批未交付 → 路径无路由 404
        assert client.post("/api/v1/memory/clear", json={"scope": "all"}).status_code == 404
        assert client.get("/api/v1/memory/export").status_code == 404
        assert client.get("/api/v1/memory/extraction/jobs").status_code == 404
        assert client.post(
            "/api/v1/memory/extraction/jobs", json={"thread_id": str(uuid.uuid4())}
        ).status_code == 404
        assert client.get("/api/v1/memory/conflicts").status_code == 404

