from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(_HERE), ".env"))
    load_dotenv(os.path.join(_HERE, ".env"))
except ImportError:
    pass

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from routes.mpp import router as mpp_router
from routes.verify import router as verify_router
from services.mpp_gate import mpp_lifespan
from services.x402_gate import configure_x402


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with (
        httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5)) as client,
        mpp_lifespan(app, client),
    ):
        app.state.x402_gate = configure_x402(client)
        try:
            yield
        finally:
            app.state.x402_gate = None


app = FastAPI(title="trac3r API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "PAYMENT-REQUIRED",
        "PAYMENT-RESPONSE",
        "WWW-Authenticate",
        "Payment-Receipt",
    ],
)

app.include_router(verify_router)
app.include_router(mpp_router)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # Keep submitted dataset values out of errors, including invalid JSON numbers.
    errors = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
    return JSONResponse({"detail": errors}, status_code=422)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}
