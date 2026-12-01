"""integration 层：webhooks 两端点（D3/s4 实装——真 app + 真测试库；requires_db）。

契约锚点（langfuse-webhooks.md v1.0 §2/§3/§4）：
- alerts：验签过 → 200 信封 {"code":"0","data":{"status":"logged"},"message":"ok"}
  （**信封边界实测钉死**：/api/webhooks/* 命中 core/middleware/response.py /api/
  前缀包装——202 非 _NO_BODY_STATUS 照包；本文件即钉死处）；
- experiments：202 data={"run_id"}（幂等：同 payload 同 run_id；冲突 409009；
  缺参 400001）；
- 四败因同码 401001 裸错误信封（exception_handled 态不二次包装）；
- 先验签后解析；两端点各自密钥；子进程 spawn monkeypatch（零真子进程）。
"""

import hashlib
import hmac
import uuid

import psycopg2
import pytest

pytestmark = pytest.mark.requires_db

SECRET_ALERT = "whsec-it-alert"
SECRET_EXPERIMENT = "whsec-it-experiment"
BODY = b'{"benchmark":"it-webhook-bench","dataset":"it-ds","config":{"k":"v"}}'


def _sign(t: int, body: bytes, secret: str) -> str:
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256)
    return f"t={t},v1={mac.hexdigest()}"


@pytest.fixture
def _webhook_secrets(monkeypatch):
    """端点密钥注入（SecretStr 形态；测试自管值零真实凭据）。"""
    from app.core.config import langfuse_settings

    monkeypatch.setattr(
        langfuse_settings, "webhook_alert_secret", type(langfuse_settings.webhook_alert_secret)(SECRET_ALERT)
    )
    monkeypatch.setattr(
        langfuse_settings,
        "webhook_experiment_secret",
        type(langfuse_settings.webhook_experiment_secret)(SECRET_EXPERIMENT),
    )


@pytest.fixture
def _no_spawn(monkeypatch):
    """子进程 spawn 缝替换（async fake 记录调用、零真进程——端点 await 面）。"""
    from app.api import webhooks as webhooks_module

    calls: list[tuple[str, str, str]] = []

    async def fake_spawn(run_id: str, benchmark: str, dataset: str) -> None:
        calls.append((run_id, benchmark, dataset))

    monkeypatch.setattr(webhooks_module, "spawn_experiment", fake_spawn)
    return calls


@pytest.fixture
def _cleanup_eval_runs(test_db):
    """清理本测创建的 eval_runs 行（benchmark 前缀 it-webhook-bench）。"""
    yield
    conn = psycopg2.connect(
        host=test_db.host,
        port=int(test_db.port),
        user=test_db.user,
        password=test_db.password,
        dbname=test_db.name,
        connect_timeout=5,
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "DELETE FROM eval_runs WHERE benchmark = %s", ("it-webhook-bench",)
            )
        conn.commit()
    finally:
        conn.close()


def _header(t: int, secret: str, body: bytes = BODY) -> dict[str, str]:
    return {"x-langfuse-signature": _sign(t, body, secret), "content-type": "application/json"}


async def test_alerts_valid_signature_envelope_pinned(async_client, _webhook_secrets):
    """信封边界钉死：200 + {code:"0", data:{status:"logged"}, message:"ok"}。"""
    import time

    response = await async_client.post(
        "/api/webhooks/langfuse/alerts",
        content=BODY,
        headers=_header(int(time.time()), SECRET_ALERT),
    )
    assert response.status_code == 200
    assert response.json() == {"code": "0", "data": {"status": "logged"}, "message": "ok"}


async def test_alerts_missing_header_401001(async_client, _webhook_secrets):
    response = await async_client.post(
        "/api/webhooks/langfuse/alerts", content=BODY, headers={"content-type": "application/json"}
    )
    assert response.status_code == 401
    body_json = response.json()
    assert body_json["code"] == "401001"
    assert "data" not in body_json  # 裸错误信封（exception_handled 不二次包装）


async def test_alerts_tampered_body_401001(async_client, _webhook_secrets):
    import time

    response = await async_client.post(
        "/api/webhooks/langfuse/alerts",
        content=BODY + b"x",
        headers=_header(int(time.time()), SECRET_ALERT),
    )
    assert response.status_code == 401
    assert response.json()["code"] == "401001"


async def test_alerts_expired_timestamp_401001(async_client, _webhook_secrets):
    import time

    response = await async_client.post(
        "/api/webhooks/langfuse/alerts",
        content=BODY,
        headers=_header(int(time.time()) - 301, SECRET_ALERT),
    )
    assert response.status_code == 401
    assert response.json()["code"] == "401001"


async def test_alerts_unconfigured_secret_401001(async_client, monkeypatch):
    """第四败因：密钥未配置（空）= 拒绝——即使签名对空密钥合法。"""
    from app.core.config import langfuse_settings

    monkeypatch.setattr(
        langfuse_settings,
        "webhook_alert_secret",
        type(langfuse_settings.webhook_alert_secret)(""),
    )
    import time

    mac = hmac.new(b"", f"{int(time.time())}.".encode() + BODY, hashlib.sha256)
    header = {"x-langfuse-signature": f"t={int(time.time())},v1={mac.hexdigest()}"}
    response = await async_client.post(
        "/api/webhooks/langfuse/alerts", content=BODY, headers=header
    )
    assert response.status_code == 401
    assert response.json()["code"] == "401001"


async def test_alerts_wrong_endpoint_secret_401001(async_client, _webhook_secrets):
    """两端点区分只按路径+各自密钥：experiment 密钥打 alerts 端点 → 401001。"""
    import time

    response = await async_client.post(
        "/api/webhooks/langfuse/alerts",
        content=BODY,
        headers=_header(int(time.time()), SECRET_EXPERIMENT),
    )
    assert response.status_code == 401


async def test_experiments_valid_202_envelope_pinned(
    async_client, _webhook_secrets, _no_spawn, _cleanup_eval_runs
):
    """202 信封钉死：{code:"0", data:{run_id}, message:"ok"}（非 _NO_BODY_STATUS 照包）。"""
    import time

    response = await async_client.post(
        "/api/webhooks/langfuse/experiments",
        content=BODY,
        headers=_header(int(time.time()), SECRET_EXPERIMENT),
    )
    assert response.status_code == 202
    payload = response.json()
    assert payload["code"] == "0" and payload["message"] == "ok"
    run_id = payload["data"]["run_id"]
    uuid.UUID(run_id)  # 合法 UUID（eval_runs.id）
    assert _no_spawn == [(run_id, "it-webhook-bench", "it-ds")]  # 子进程缝被调


async def test_experiments_idempotent_same_run_id(
    async_client, _webhook_secrets, _no_spawn, _cleanup_eval_runs
):
    """幂等：同 benchmark+dataset+config 在跑 → 同 run_id（两次 spawn 同 id）。"""
    import time

    headers = _header(int(time.time()), SECRET_EXPERIMENT)
    first = await async_client.post(
        "/api/webhooks/langfuse/experiments", content=BODY, headers=headers
    )
    second = await async_client.post(
        "/api/webhooks/langfuse/experiments", content=BODY, headers=headers
    )
    assert first.status_code == 202 and second.status_code == 202
    assert first.json()["data"]["run_id"] == second.json()["data"]["run_id"]
    assert len(_no_spawn) == 2
    assert _no_spawn[0][0] == _no_spawn[1][0]


async def test_experiments_conflict_409009(
    async_client, _webhook_secrets, _no_spawn, _cleanup_eval_runs
):
    """冲突：同 benchmark+dataset 不同 config 在跑 → 409/409009。"""
    import time

    headers = _header(int(time.time()), SECRET_EXPERIMENT)
    first = await async_client.post(
        "/api/webhooks/langfuse/experiments", content=BODY, headers=headers
    )
    assert first.status_code == 202
    other = BODY.replace(b'"k":"v"', b'"k":"v2"')
    response = await async_client.post(
        "/api/webhooks/langfuse/experiments",
        content=other,
        headers=_header(int(time.time()), SECRET_EXPERIMENT, other),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "409009"


async def test_experiments_missing_fields_400001(async_client, _webhook_secrets, _no_spawn):
    import time

    body = b'{"benchmark":"it-webhook-bench"}'
    response = await async_client.post(
        "/api/webhooks/langfuse/experiments",
        content=body,
        headers=_header(int(time.time()), SECRET_EXPERIMENT, body),
    )
    assert response.status_code == 400
    assert response.json()["code"] == "400001"
    assert _no_spawn == []  # 缺参零 spawn


async def test_experiments_spawn_failure_marks_run_failed(
    async_client, _webhook_secrets, _cleanup_eval_runs, test_db, monkeypatch
):
    """评审修复轮 1 P1-4：spawn 失败 → 刚建 running 行置 failed（防孤儿锁死通道）
    → 500 上抛（全局兜底）。spawn 缝用 async raise fake（走端点回滚分支）。"""
    import time

    from app.api import webhooks as webhooks_module

    async def failing_spawn(run_id: str, benchmark: str, dataset: str) -> None:
        raise RuntimeError("spawn boom")

    monkeypatch.setattr(webhooks_module, "spawn_experiment", failing_spawn)
    # spawn 失败已转抛业务异常 DatabaseException(500001)——内层 ExceptionMiddleware
    # 正常回信封，共享 async_client 直用（无裸重抛面）
    response = await async_client.post(
        "/api/webhooks/langfuse/experiments",
        content=BODY,
        headers=_header(int(time.time()), SECRET_EXPERIMENT),
    )
    assert response.status_code == 500
    assert response.json()["code"] == "500001"  # 业务异常信封（非裸重抛）
    conn = psycopg2.connect(
        host=test_db.host,
        port=int(test_db.port),
        user=test_db.user,
        password=test_db.password,
        dbname=test_db.name,
        connect_timeout=5,
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status FROM eval_runs WHERE benchmark = %s",
                ("it-webhook-bench",),
            )
            rows = cursor.fetchall()
        assert rows and all(row[0] == "failed" for row in rows)  # 无孤儿 running 行
    finally:
        conn.close()


async def test_experiments_run_row_persisted_running(
    async_client, _webhook_secrets, _no_spawn, _cleanup_eval_runs, test_db
):
    """eval_runs 行落库面：status=running + config_snapshot 承载 dataset/config_hash。"""
    import time

    response = await async_client.post(
        "/api/webhooks/langfuse/experiments",
        content=BODY,
        headers=_header(int(time.time()), SECRET_EXPERIMENT),
    )
    run_id = response.json()["data"]["run_id"]
    conn = psycopg2.connect(
        host=test_db.host,
        port=int(test_db.port),
        user=test_db.user,
        password=test_db.password,
        dbname=test_db.name,
        connect_timeout=5,
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status, config_snapshot FROM eval_runs WHERE id = %s",
                (run_id,),
            )
            row = cursor.fetchone()
        assert row is not None
        status, snapshot = row
        assert status == "running"
        import json as _json

        snapshot_dict = _json.loads(snapshot) if isinstance(snapshot, str) else snapshot
        assert snapshot_dict["dataset"] == "it-ds"
        assert len(snapshot_dict["config_hash"]) == 64
    finally:
        conn.close()
