"""ASGI entry point: `uvicorn receptionist.main:create_app --factory`."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from receptionist.core.config import Environment, Settings, get_settings
from receptionist.core.db import create_engine, create_session_factory
from receptionist.core.errors import install_error_handlers
from receptionist.core.health import router as health_router
from receptionist.core.logging import RequestContextMiddleware, configure_logging
from receptionist.core.redis import create_redis
from receptionist.integrations.llm.factory import create_llm_client
from receptionist.integrations.messaging.factory import create_sms_sender
from receptionist.modules.agent.router import router as agent_router
from receptionist.modules.analytics.router import router as analytics_router
from receptionist.modules.calls.router import router as calls_router
from receptionist.modules.catalog.router import router as catalog_router
from receptionist.modules.guest.router import router as guest_router
from receptionist.modules.messaging.router import router as messaging_router
from receptionist.modules.scheduling.router import router as scheduling_router
from receptionist.modules.telephony.providers import create_voice_providers
from receptionist.modules.telephony.router import page_router as voice_page_router
from receptionist.modules.telephony.router import router as voice_router
from receptionist.modules.tenancy.router import router as tenancy_router


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        redis = create_redis(settings)
        app.state.session_factory = create_session_factory(engine)
        app.state.redis = redis
        llm = create_llm_client(settings)
        app.state.llm = llm
        # Only for the dashboard's "is the phone there?" check: the worker does the sending.
        sms_sender = create_sms_sender(settings)
        app.state.sms_sender = sms_sender
        voice = create_voice_providers(settings)
        app.state.voice = voice
        app.state.voice_calls = 0
        # In the background: the API shouldn't wait for models, and the first call goes faster.
        loading = asyncio.create_task(asyncio.to_thread(voice.load)) if voice else None
        try:
            yield
        finally:
            if loading is not None:
                loading.cancel()
            await llm.aclose()
            await sms_sender.aclose()
            await redis.aclose()
            await engine.dispose()

    is_prod = settings.app_env is Environment.PROD
    app = FastAPI(
        title="AI Receptionist",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if is_prod else "/docs",
        redoc_url=None,
        openapi_url=None if is_prod else "/openapi.json",
    )
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)
    app.include_router(health_router)

    api_v1 = APIRouter(prefix="/api/v1")
    api_v1.include_router(tenancy_router)
    api_v1.include_router(guest_router)
    api_v1.include_router(catalog_router)
    api_v1.include_router(scheduling_router)
    api_v1.include_router(calls_router)
    api_v1.include_router(agent_router)
    api_v1.include_router(voice_router)
    api_v1.include_router(analytics_router)
    api_v1.include_router(messaging_router)
    app.include_router(api_v1)
    if not is_prod:
        app.include_router(voice_page_router)
    return app
