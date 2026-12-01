from __future__ import annotations

import logging
import os
import re
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from decimal import Decimal

import httpx
from fastapi import FastAPI, HTTPException, Request
from mpp.methods.tempo import OUSD
from mpp.methods.tempo import server as tempo
from mpp.server import InternalPaymentError, Mpp, PaymentResult
from mpp.server import Request as PaymentRequest
from mpp.stores import RedisStore, SQLiteStore
from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)
TEMPO_CHAIN_ID = 4217
MPP_ROUTE = "/mpp/verify"
MPPHandler = Callable[[PaymentRequest], Awaitable[PaymentResult]]


async def _configure_mpp(resources: AsyncExitStack) -> MPPHandler | None:
    enabled = os.getenv("MPP_ENABLED", "true").strip().lower()
    if enabled in {"0", "false", "no"}:
        return None
    if enabled not in {"1", "true", "yes"}:
        raise ValueError("MPP_ENABLED must be a boolean")

    recipient = os.getenv("MPP_PAY_TO", "").strip()
    secret_key = os.getenv("MPP_SECRET_KEY", "").strip()
    redis_url = os.getenv("MPP_REDIS_URL", "").strip()
    sqlite_path = os.getenv("MPP_SQLITE_PATH", "").strip()
    if not any((recipient, secret_key, redis_url, sqlite_path)):
        return None

    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", recipient) or int(recipient, 16) == 0:
        raise ValueError("MPP_PAY_TO must be a nonzero Tempo address")
    if not secret_key:
        raise ValueError("MPP_SECRET_KEY is required")
    if bool(redis_url) == bool(sqlite_path) or sqlite_path == ":memory:":
        raise ValueError("Set one of MPP_REDIS_URL or a file path in MPP_SQLITE_PATH")

    price = os.getenv("MPP_PRICE", "0.01").strip()
    if not re.fullmatch(r"[0-9]{1,71}(?:\.[0-9]{1,6})?", price) or Decimal(price) <= 0:
        raise ValueError("MPP_PRICE must be a positive OUSD amount with up to six decimal places")

    rpc_url = os.getenv("MPP_RPC_URL", "").strip() or None
    if rpc_url:
        url = httpx.URL(rpc_url)
        if url.scheme not in {"http", "https"} or not url.host:
            raise ValueError("MPP_RPC_URL must be an absolute HTTP(S) URL")

    redis = None
    if redis_url:
        redis = await resources.enter_async_context(
            Redis.from_url(redis_url, socket_connect_timeout=3, socket_timeout=3)
        )
        store = RedisStore(redis, key_prefix="trac3r:mpp:")
    else:
        store = await resources.enter_async_context(await SQLiteStore.create(sqlite_path))

    rpc_client = await resources.enter_async_context(
        httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5))
    )
    payment = Mpp(
        methods=tempo.charge(
            recipient=recipient,
            chain_id=TEMPO_CHAIN_ID,
            rpc_url=rpc_url,
            currencies=[OUSD],
            http_client=rpc_client,
        ),
        secret_key=secret_key,
        store=store,
    )
    handler = payment.charge(
        amount=price,
        description="Verify a TRAC3R dataset",
        body=lambda request: request.body,
    )

    async def check_payment(request: PaymentRequest) -> PaymentResult:
        if redis is not None:
            # Check the replay store before issuing an offer a push client might pay onchain.
            await redis.ping()
        return await handler(request)

    return check_payment


@asynccontextmanager
async def payment_lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.mpp_gate = None
    async with AsyncExitStack() as resources:
        try:
            app.state.mpp_gate = await _configure_mpp(resources)
        except (OSError, ValueError, sqlite3.Error, RedisError, httpx.InvalidURL) as exc:
            logger.warning("MPP is unavailable because setup failed (%s)", type(exc).__name__)
        try:
            yield
        finally:
            app.state.mpp_gate = None


async def settle_mpp(request: Request) -> PaymentResult:
    gate: MPPHandler | None = getattr(request.app.state, "mpp_gate", None)
    if gate is None:
        raise HTTPException(
            503, "MPP payments are unavailable", headers={"Cache-Control": "no-store"}
        )

    authorization = request.headers.getlist("authorization")
    if len(authorization) > 1:
        raise HTTPException(
            400, "Send one Authorization header", headers={"Cache-Control": "no-store"}
        )

    payment_request = PaymentRequest(
        method=request.method,
        url=str(request.url),
        headers={"Authorization": authorization[0]} if authorization else None,
        body=await request.body(),
        route=MPP_ROUTE,
    )
    try:
        return await gate(payment_request)
    except (InternalPaymentError, RedisError, sqlite3.Error, httpx.HTTPError) as exc:
        logger.warning("MPP payment could not be confirmed (%s)", type(exc).__name__)
        raise HTTPException(
            503, "MPP payment could not be confirmed", headers={"Cache-Control": "no-store"}
        ) from exc
