"""webhooks 端点（D3 实装——POST /api/webhooks/langfuse/{alerts/experiments}，
langfuse-webhooks.md v1.0 §1/§2 全形状）。

- **先验签后解析 JSON**（D3 顺序约束）：verify_webhook_signature（±300s 含边界、
  compare_digest 常量时间、四败因同码 401001 不泄露败因与配置状态）；
- **alerts**：只落 INFO 日志零持久化（天然幂等零去重义务），200；
- **experiments**：202 data={"run_id"}——幂等/冲突裁决委托
  app.services.webhook_runs.resolve_run_id（同 benchmark+dataset+config 哈希已有
  running 行 → 同 run_id；同 benchmark 其他 config 在跑 → 409009）；建行后起评测
  子进程（app.benchmarks.experiment_runner.spawn_experiment，cwd=仓库根）；
- **两端点区分只按路径+各自密钥**，零 payload 嗅探；
- **信封边界**：`/api/webhooks` 前缀命中 core/middleware/response.py `/api/` 前缀
  包装——成功响应出 `{code:"0", data, message:"ok"}` 信封（202 非 _NO_BODY_STATUS
  照包）；错误经全局异常处理器出裸 `{"code","message"}`（exception_handled 态不
  二次包装）——test_webhooks_api 实测钉死。
"""

import json
from typing import Any

from fastapi import APIRouter, Request

from app.benchmarks.experiment_runner import spawn_experiment
from app.core.config import langfuse_settings
from app.core.logger import AgentLog
from app.db.session import get_session_factory
from app.exception import BadRequestException
from app.exception.database import DatabaseException
from app.exception.webhook import WebhookUnauthorizedException
from app.services.webhook_runs import config_hash, resolve_run_id
from app.utils.webhook_signature import verify_webhook_signature

router = APIRouter(prefix="/api/webhooks/langfuse", tags=["webhooks"])


def _secret(kind: str) -> str:
    """端点密钥（alerts/experiments 各自密钥；空=四败因之「密钥未配置」拒绝）。"""
    setting = (
        langfuse_settings.webhook_alert_secret
        if kind == "alerts"
        else langfuse_settings.webhook_experiment_secret
    )
    return setting.get_secret_value()


def _verify(request: Request, body: bytes, secret: str) -> None:
    """先验签后解析（D3 顺序约束钉字）；失败统一 401001 不泄露败因。"""
    header = request.headers.get("x-langfuse-signature")
    if not verify_webhook_signature(body, header, secret):
        raise WebhookUnauthorizedException(
            "webhook 签名校验失败",
            detail=f"path={request.url.path} header_present={bool(header)}",
        )


@router.post("/alerts")
async def langfuse_alerts(request: Request) -> dict[str, str]:
    """告警通道（200 幂等零持久化）：验签 → INFO 日志。"""
    body = await request.body()
    _verify(request, body, _secret("alerts"))
    payload: dict[str, Any] = {}
    if body:
        try:
            payload = json.loads(body)
        except ValueError:
            payload = {"raw_bytes": len(body)}  # 告警面不强约束 schema——只记不崩
    AgentLog(
        message=(
            f"langfuse webhook alert received: keys={sorted(map(str, payload))[:8]} "
            f"bytes={len(body)}"
        ),
        graph="webhooks",
    ).info()
    return {"status": "logged"}


@router.post("/experiments", status_code=202)
async def langfuse_experiments(request: Request) -> dict[str, str]:
    """实验通道：验签 → 幂等/冲突裁决 → 建 running 行 → 起子进程 → 202。"""
    body = await request.body()
    _verify(request, body, _secret("experiments"))
    payload: dict[str, Any] = json.loads(body) if body else {}
    benchmark = str(payload.get("benchmark") or "")
    dataset = str(payload.get("dataset") or "")
    if not benchmark or not dataset:
        raise BadRequestException(
            "payload 需含 benchmark 与 dataset",
            detail=f"payload keys={sorted(map(str, payload))}",
        )
    raw_config = payload.get("config")
    config: dict[str, Any] = raw_config if isinstance(raw_config, dict) else {}
    run_id = await resolve_run_id(
        benchmark,
        dataset,
        config_hash(benchmark, dataset, config),
        session_factory=get_session_factory(),
    )
    # spawn 失败回滚（评审修复轮 1 P1-4）：置 failed 收口刚建行再转抛业务异常
    # （500001 走内层 ExceptionMiddleware 正常信封——裸 Exception 会被
    # ServerErrorMiddleware 重抛打断 ASGI 面）——防孤儿 running 行锁死幂等/冲突裁决
    try:
        await spawn_experiment(run_id, benchmark, dataset)
    except Exception as spawn_exc:
        from app.services.webhook_runs import mark_run_failed

        await mark_run_failed(
            run_id,
            "spawn 失败（async 直投异常）——通道降级记录留档",
            session_factory=get_session_factory(),
        )
        raise DatabaseException(
            "评测子进程启动失败",
            original_exception=spawn_exc,
        ) from spawn_exc
    AgentLog(
        message=(
            f"langfuse webhook experiment accepted: run_id={run_id} "
            f"benchmark={benchmark}"
        ),
        graph="webhooks",
    ).info()
    return {"run_id": run_id}
