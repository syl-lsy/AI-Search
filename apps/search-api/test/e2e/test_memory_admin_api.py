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

P1 写面（M6 批次 5 翻改）：POST/PATCH/DELETE items、clear、export、PUT profile、
restore、conflicts ×2 九端点真 HTTP 正向契约断言（创建/编辑经真嵌入通道——与 live
链同源）；**extraction jobs ×3 仍归批次 6**——路由面不存在（404 纯框架形态）红线
保留为负向断言。
"""
import json
import os
import time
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


# ---- P1 写面九端点（M6 批次 5；真 HTTP + 真服务 + 真 store 行正向契约） ----


def test_p1_create_item_201_duplicate_and_pii_gate() -> None:
    conn, _cursor = _setup()
    try:
        with httpx.Client(base_url=BASE_URL, timeout=60) as client:
            # §4.5 新建：201 + 17 键 face（origin=user_manual）
            resp = client.post(
                "/api/v1/memory/items",
                json={"text": "e2e 手工添加的部署环境偏好", "category": "fact"},
            )
            assert resp.status_code == 201
            body = resp.json()
            assert body["code"] == "0"
            item = body["data"]
            assert set(item.keys()) == _ITEM_KEYS
            assert item["origin"] == "user_manual" and item["confidence"] == 1.0
            assert item["thread_id"] is None and item["turn_id"] is None
            # 精确去重：同文本 → 既有条目 201（BE-1 清偿：契约 §4.5 仅定义 201 单一形态）
            dup = client.post(
                "/api/v1/memory/items", json={"text": "e2e 手工添加的部署环境偏好"}
            )
            assert dup.status_code == 201
            assert dup.json()["data"]["memory_id"] == item["memory_id"]
            # PII 门手工路径：400001 直拒（不列举类目）
            pii = client.post(
                "/api/v1/memory/items", json={"text": "我的手机号是13812345678请记住"}
            )
            assert pii.status_code == 400
            pii_body = pii.json()
            assert pii_body["code"] == "400001"
            assert pii_body["message"] == "含敏感信息，未保存"
            # 校验面：空串/超 500/枚举越界 → 400001
            for bad in ({"text": ""}, {"text": "x" * 501},
                        {"text": "合法", "category": "bogus"}):
                bad_resp = client.post("/api/v1/memory/items", json=bad)
                assert bad_resp.status_code == 400, bad
                assert bad_resp.json()["code"] == "400001", bad
    finally:
        _teardown(conn)


def test_p1_patch_delete_clear_roundtrip() -> None:
    conn, _cursor = _setup()
    try:
        with httpx.Client(base_url=BASE_URL, timeout=60) as client:
            created = client.post(
                "/api/v1/memory/items", json={"text": "e2e 待编辑条目", "category": "fact"}
            )
            assert created.status_code == 201
            key = created.json()["data"]["memory_id"]
            # §4.6 编辑：origin→user_edit、text 更新
            patched = client.patch(f"/api/v1/memory/items/{key}", json={"text": "e2e 编辑后"})
            assert patched.status_code == 200
            patched_body = patched.json()
            assert patched_body["code"] == "0"
            assert patched_body["data"]["text"] == "e2e 编辑后"
            assert patched_body["data"]["origin"] == "user_edit"
            # PII 门编辑路径 + 空体校验
            pii = client.patch(f"/api/v1/memory/items/{key}",
                               json={"text": "邮箱是foo@bar.com备查"})
            assert pii.status_code == 400 and pii.json()["code"] == "400001"
            empty = client.patch(f"/api/v1/memory/items/{key}", json={})
            assert empty.status_code == 400 and empty.json()["code"] == "400001"
            # 跨用户越权：404001 同形（不泄漏存在性）
            probe = client.patch(
                f"/api/v1/memory/items/{uuid.uuid4()}", json={"text": "改"}
            )
            assert probe.status_code == 404 and probe.json()["code"] == "404001"
            # §4.7 删除：物理删除 + 复删 404001
            deleted = client.delete(f"/api/v1/memory/items/{key}")
            assert deleted.status_code == 200
            assert deleted.json()["data"] == {"deleted": True}
            again = client.delete(f"/api/v1/memory/items/{key}")
            assert again.status_code == 404 and again.json()["code"] == "404001"
            # §4.8 清空：缺省 scope=all + auto 形态
            cleared = client.post("/api/v1/memory/clear", json={"scope": "auto"})
            assert cleared.status_code == 200
            assert set(cleared.json()["data"].keys()) == {"deleted"}
            cleared_all = client.post("/api/v1/memory/clear")
            assert cleared_all.status_code == 200
            assert set(cleared_all.json()["data"].keys()) == {"deleted"}
            # 非法 scope → 400001
            bad_scope = client.post("/api/v1/memory/clear", json={"scope": "bogus"})
            assert bad_scope.status_code == 400 and bad_scope.json()["code"] == "400001"
    finally:
        _teardown(conn)


def test_p1_export_contract() -> None:
    conn, _cursor = _setup()
    try:
        with httpx.Client(base_url=BASE_URL, timeout=60) as client:
            created = client.post(
                "/api/v1/memory/items", json={"text": "e2e 导出条目", "category": "fact"}
            )
            assert created.status_code == 201
            resp = client.get("/api/v1/memory/export")
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("application/json")
            disposition = resp.headers["content-disposition"]
            assert "attachment" in disposition and "memories_" in disposition
            body = resp.json()
            assert body["schema_version"] == 1  # 顶层键——未走 /api/ 成功信封
            assert body["user_id"] == _SEED_USER_ID
            assert body["exported_at"]
            assert body["profile"] == {"markdown": ""}
            texts = {i["text"] for i in body["items"]}
            assert "e2e 导出条目" in texts
            assert all(set(i.keys()) == _ITEM_KEYS for i in body["items"])
    finally:
        _teardown(conn)


def test_p1_put_profile_contract() -> None:
    conn, _cursor = _setup()
    try:
        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            # profile_enabled 缺省 false：非空 markdown → 403001 画像功能未开启
            denied = client.put("/api/v1/memory/profile", json={"markdown": "e2e 画像内容"})
            assert denied.status_code == 403
            assert denied.json()["code"] == "403001"
            # 开启画像开关 → 写入 200 + 回读
            assert client.put(
                "/api/v1/memory/settings", json={"profile_enabled": True}
            ).status_code == 200
            written = client.put(
                "/api/v1/memory/profile", json={"markdown": "e2e 画像内容"}
            )
            assert written.status_code == 200
            assert written.json()["code"] == "0"
            assert set(written.json()["data"].keys()) == {"markdown", "updated_at"}
            assert client.get("/api/v1/memory/profile").json()["data"]["markdown"] == "e2e 画像内容"
            # PII 门：命中 400001 直拒不落库
            pii = client.put(
                "/api/v1/memory/profile",
                json={"markdown": "联系邮箱是foo@bar.com请记好"},
            )
            assert pii.status_code == 400 and pii.json()["code"] == "400001"
            # 校验面：超 2000 / 缺 markdown → 400001
            for bad in ({"markdown": "x" * 2001}, {}):
                bad_resp = client.put("/api/v1/memory/profile", json=bad)
                assert bad_resp.status_code == 400, bad
                assert bad_resp.json()["code"] == "400001", bad
            # 空 markdown=清空画像（200；store 键清除 → GET 空文档占位）
            cleared = client.put("/api/v1/memory/profile", json={"markdown": ""})
            assert cleared.status_code == 200
            assert cleared.json()["data"]["markdown"] == ""
            assert client.get("/api/v1/memory/profile").json()["data"] == {
                "markdown": "",
                "updated_at": None,
            }
    finally:
        _teardown(conn)


def test_p1_restore_contract() -> None:
    conn, cursor = _setup()
    try:
        now = datetime.now(timezone.utc)
        old_key = str(uuid.uuid4())
        new_key = str(uuid.uuid4())
        _seed_store_row(cursor, _MEM_PREFIX, old_key,
                        _mem_value("e2e 旧事实", validity="superseded") | {"superseded_by": new_key}, now)
        _seed_store_row(cursor, _MEM_PREFIX, new_key, _mem_value("e2e 新事实"), now)
        conn.commit()
        with httpx.Client(base_url=BASE_URL, timeout=60) as client:
            # §4.15：superseded → current + 链上翻转
            resp = client.post(f"/api/v1/memory/items/{old_key}/restore")
            assert resp.status_code == 200
            body = resp.json()
            assert body["code"] == "0"
            assert body["data"]["memory_id"] == old_key
            assert body["data"]["validity"] == "current"
            assert body["data"]["superseded_by"] is None
            # 幂等版本语义：已 current 条目再 restore → 400001
            again = client.post(f"/api/v1/memory/items/{old_key}/restore")
            assert again.status_code == 400 and again.json()["code"] == "400001"
            # 不存在 → 404001
            missing = client.post(f"/api/v1/memory/items/{uuid.uuid4()}/restore")
            assert missing.status_code == 404 and missing.json()["code"] == "404001"
    finally:
        _teardown(conn)


def test_p1_conflicts_list_and_resolve_contract() -> None:
    conn, cursor = _setup()
    try:
        now = datetime.now(timezone.utc)
        old_key = str(uuid.uuid4())
        new_key = str(uuid.uuid4())
        _seed_store_row(cursor, _MEM_PREFIX, old_key, _mem_value("e2e 用户喜欢喝咖啡"), now)
        _seed_store_row(
            cursor, _MEM_PREFIX, new_key,
            _mem_value("e2e 用户讨厌喝咖啡", category="fact", validity="pending_review")
            | {
                "review": {
                    "against": old_key,
                    "created_at": "2026-12-05T00:00:00+00:00",
                    "deadline": "2026-12-12T00:00:00+00:00",
                },
            },
            now,
        )
        conn.commit()
        with httpx.Client(base_url=BASE_URL, timeout=60) as client:
            # §4.16 列表 face
            resp = client.get("/api/v1/memory/conflicts")
            assert resp.status_code == 200
            body = resp.json()
            assert body["code"] == "0"
            assert body["data"]["total"] == 1
            conflict = body["data"]["items"][0]
            assert set(conflict.keys()) == {"memory_id", "text_head", "against", "review", "policy"}
            assert conflict["memory_id"] == new_key
            assert conflict["against"]["memory_id"] == old_key
            assert conflict["policy"] == "hybrid"
            # status 越界 → 400001
            bad = client.get("/api/v1/memory/conflicts", params={"status": "bogus"})
            assert bad.status_code == 400 and bad.json()["code"] == "400001"
            # §4.17 resolve：verdict=new → 200 {"resolved": true}
            resolved = client.post(
                f"/api/v1/memory/conflicts/{new_key}/resolve",
                json={"verdict": "new", "note": "e2e 备注"},
            )
            assert resolved.status_code == 200
            assert resolved.json()["data"] == {"resolved": True}
            # 幂等：已裁决再 resolve → 400001
            twice = client.post(
                f"/api/v1/memory/conflicts/{new_key}/resolve", json={"verdict": "old"}
            )
            assert twice.status_code == 400 and twice.json()["code"] == "400001"
            # verdict 枚举越界 → 400001；不存在 → 404001
            bad_verdict = client.post(
                f"/api/v1/memory/conflicts/{new_key}/resolve", json={"verdict": "bogus"}
            )
            assert bad_verdict.status_code == 400 and bad_verdict.json()["code"] == "400001"
            missing = client.post(
                f"/api/v1/memory/conflicts/{uuid.uuid4()}/resolve", json={"verdict": "new"}
            )
            assert missing.status_code == 404 and missing.json()["code"] == "404001"
    finally:
        _teardown(conn)


def _seed_job_thread(cursor: Any, *, turn_specs: list[dict[str, Any]]) -> str:
    """直种 threads/turns 行（内联单行 SQL + %s 参数元组——零拼接零 f-string）。

    turn_specs 形态：{"incognito": bool, "cancel_reason": str|None, "answer": bool}。
    """
    thread_id = str(uuid.uuid4())
    cursor.execute(
        "INSERT INTO threads (id, user_id, title) VALUES (%s, %s, %s)",
        (thread_id, _SEED_USER_ID, "MB4 jobs e2e 线程"),
    )
    for spec in turn_specs:
        cursor.execute(
            "INSERT INTO turns (id, thread_id, user_id, mode, status, query, answer_md, "
            "chat_model_key, model_name, incognito, cancel_reason) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                str(uuid.uuid4()),
                thread_id,
                _SEED_USER_ID,
                "fast",
                "canceled" if spec.get("cancel_reason") else "completed",
                "MB4 e2e 测试问题？",
                "MB4 e2e 测试答案。" if spec.get("answer") else None,
                "qwen",
                "e2e-model",
                bool(spec.get("incognito", False)),
                spec.get("cancel_reason"),
            ),
        )
    return thread_id


def _cleanup_job_thread(cursor: Any, thread_id: str) -> None:
    """jobs/turns/threads 逆 FK 序清场（全部参数绑定；memory 四表随用例尾清）。"""
    cursor.execute("DELETE FROM memory_extraction_jobs WHERE thread_id = %s", (thread_id,))
    cursor.execute("DELETE FROM turns WHERE thread_id = %s", (thread_id,))
    cursor.execute("DELETE FROM threads WHERE id = %s", (thread_id,))


def test_p1_extraction_jobs_contract() -> None:
    """批次 6 翻面（MB4 交付）：extraction jobs ×3 真路由正向契约断言（§4.12~4.14）。

    断言面（全部真 HTTP + 真服务进程 + 真 worker 全链）：
    - GET jobs 列表：200 信封 face {total, items[]}；
    - GET jobs/{random}：404 + 404001（域错误码，非框架 404——翻面核心）；
    - POST jobs：404001（线程不存在）→ 403001（memory_enabled=false，finally 还原）；
    - POST jobs 201 {job_id, status:"pending"}：无痕+rollback 轮线程 → worker 消费至
      skipped（无痕输入物理过滤的零 LLM 全链证明）+ 详情 face（applied/input_turn_ids
      在、candidates 不进 API）；
    - POST 二连发：409004（活动任务互斥——真活动窗内断言，poll 至终态后清场）。
    """
    conn = _connect()
    conn.autocommit = True
    cursor = conn.cursor()
    seeded_threads: list[str] = []
    try:
        _delete_prefix(cursor, _MEM_PREFIX)
        _restore_settings_defaults()
        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            # 列表 face
            listing = client.get("/api/v1/memory/extraction/jobs?limit=50&offset=0")
            assert listing.status_code == 200
            assert listing.json()["code"] == "0"
            assert set(listing.json()["data"]) == {"total", "items"}
            # 详情：不存在 → 404001（域错误码）
            missing = client.get(f"/api/v1/memory/extraction/jobs/{uuid.uuid4()}")
            assert missing.status_code == 404
            assert missing.json()["code"] == "404001"
            # 手动触发：线程不存在 → 404001
            absent = client.post(
                "/api/v1/memory/extraction/jobs", json={"thread_id": str(uuid.uuid4())}
            )
            assert absent.status_code == 404
            assert absent.json()["code"] == "404001"
            # 先种真实线程（404001 优先于 403001——§4.14 错误列表顺序，service 层
            # 先判线程存在性再判开关；不存在的线程无论开关恒 404001）
            incognito_thread = _seed_job_thread(
                cursor,
                turn_specs=[
                    {"incognito": True, "answer": True},
                    {"incognito": False, "cancel_reason": "rolled_back", "answer": False},
                ],
            )
            seeded_threads.append(incognito_thread)
            # 手动触发：memory_enabled=false → 403001（真实线程——隔离开关错误码面）
            off = client.put("/api/v1/memory/settings", json={"memory_enabled": False})
            assert off.status_code == 200
            disabled = client.post(
                "/api/v1/memory/extraction/jobs", json={"thread_id": incognito_thread}
            )
            assert disabled.status_code == 403
            assert disabled.json()["code"] == "403001"
            client.put("/api/v1/memory/settings", json={"memory_enabled": True})
            assert client.get("/api/v1/memory/settings").json()["data"]["memory_enabled"] is True
            # 201 + worker 全链至 skipped（增量全无痕/rollback → 无新内容语义）
            created = client.post(
                "/api/v1/memory/extraction/jobs", json={"thread_id": incognito_thread}
            )
            assert created.status_code == 201
            assert created.json()["code"] == "0"
            job_id = created.json()["data"]["job_id"]
            # 增量全为无痕/rollback 轮 → 建行即 skipped（无新内容语义，§3.3——201
            # 响应投真实终态；§4.14 示例 face 的 "pending" 为有输入任务形态）
            assert created.json()["data"]["status"] == "skipped"
            detail = client.get(f"/api/v1/memory/extraction/jobs/{job_id}")
            assert detail.status_code == 200
            data = detail.json()["data"]
            assert set(data) == {
                "job_id", "thread_id", "trigger_type", "status", "input_turn_count",
                "applied_count", "fail_reason", "usage", "started_at", "finished_at",
                "created_at", "applied", "input_turn_ids",
            }
            assert data["input_turn_ids"] == []  # 无痕/rollback 物理不进输入
            assert data["input_turn_count"] == 0  # input_turn_count 只计非无痕轮
            assert "candidates" not in data  # candidates 原始输出不进 API
            # worker 异步消费至 skipped（有界等待——零 LLM 依赖的快速路径）
            final_status: str | None = None
            for _ in range(60):
                probe = client.get(f"/api/v1/memory/extraction/jobs/{job_id}")
                final_status = probe.json()["data"]["status"]
                if final_status in ("completed", "failed", "skipped"):
                    break
                time.sleep(0.5)
            assert final_status == "skipped", f"worker 未至 skipped：{final_status}"
            skipped_detail = client.get(f"/api/v1/memory/extraction/jobs/{job_id}").json()["data"]
            assert skipped_detail["finished_at"] is not None
            assert skipped_detail["applied"] == []

            # 409004：活动任务互斥（增量含真轮 → 任务活动窗内二连发）
            real_thread = _seed_job_thread(
                cursor, turn_specs=[{"incognito": False, "answer": True}]
            )
            seeded_threads.append(real_thread)
            first = client.post(
                "/api/v1/memory/extraction/jobs", json={"thread_id": real_thread}
            )
            assert first.status_code == 201
            second = client.post(
                "/api/v1/memory/extraction/jobs", json={"thread_id": real_thread}
            )
            assert second.status_code == 409, second.text
            assert second.json()["code"] == "409004"
            # 首任务 poll 至终态（真 LLM 管道——结构性断言，终态任意三种皆合法）
            terminal: str | None = None
            for _ in range(120):
                probe = client.get(
                    f"/api/v1/memory/extraction/jobs/{first.json()['data']['job_id']}"
                )
                terminal = probe.json()["data"]["status"]
                if terminal in ("completed", "failed", "skipped"):
                    break
                time.sleep(0.5)
            assert terminal in ("completed", "failed", "skipped"), f"未终态：{terminal}"
    finally:
        for thread_id in seeded_threads:
            _cleanup_job_thread(cursor, thread_id)
        # store 域清场（真实管道任务可能落记忆条目/profile——本文件种子 prefix 定界）
        for prefix in (_MEM_PREFIX, _PROFILE_PREFIX):
            _delete_prefix(cursor, prefix)
        cursor.execute("DELETE FROM memory_events", ())
        cursor.execute("DELETE FROM user_memory_settings WHERE user_id = %s", (_SEED_USER_ID,))
        conn.commit()
        conn.close()
        _restore_settings_defaults()

