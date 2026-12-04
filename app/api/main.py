"""Drona HQ sales automation API.

Imports are relative to this directory, so run it from here:

    cd app/api
    uvicorn main:app --reload --port 8000

In production (Railway) the same is done by railway.json, which binds
to 0.0.0.0 on the platform-supplied $PORT.
"""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from core.config import (
    FRONTEND_URL_REGEX,
    FRONTEND_URLS,
    PROJECT_NAME,
    VERSION,
)
from core.jobs import start_background
from routers import (
    agents,
    analytics,
    automation,
    campaigns,
    companies,
    conversations,
    knowledge,
    webhooks,
)
from routers import profile as profile_router


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Run the job worker and follow-up scheduler alongside the API."""

    stop = asyncio.Event()
    tasks = start_background(stop)

    yield

    stop.set()

    for task in tasks:
        task.cancel()

    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(
    lifespan=lifespan,
    title=PROJECT_NAME,
    description=(
        "Backend for the autonomous SDR platform: campaigns, ICPs, "
        "prospects, the campaign knowledge base and the agent pipeline."
    ),
    version=VERSION,
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=FRONTEND_URLS,
    allow_origin_regex=FRONTEND_URL_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(profile_router.router)
app.include_router(campaigns.router)
app.include_router(knowledge.router)
app.include_router(companies.router)
app.include_router(conversations.router)
app.include_router(agents.router)
app.include_router(automation.router)
app.include_router(analytics.router)
app.include_router(webhooks.router)


@app.get("/", tags=["health"])
async def root():
    return {
        "status": "ok",
        "service": "drona-hq-sales-automation-api",
        "version": VERSION,
        "docs": "/docs",
    }


@app.get("/health", tags=["health"])
async def health():
    """Liveness plus a cheap database round trip."""

    from db.supabase_client import supabase

    try:
        supabase.table("campaigns").select("id").limit(1).execute()

        database = "connected"

    except Exception as exc:
        print("[HEALTH] Database check failed:", exc)

        database = "unavailable"

    return {
        "status": "healthy" if database == "connected" else "degraded",
        "database": database,
    }
