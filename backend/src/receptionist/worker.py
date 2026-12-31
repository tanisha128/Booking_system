"""arq worker entry point: `arq receptionist.worker.WorkerSettings`.

Settings are read at import time because arq reads `WorkerSettings` as a plain
class; only the arq CLI should import this module.
"""

from typing import Any, ClassVar

from arq import cron
from arq.connections import RedisSettings

from receptionist.core.config import get_settings
from receptionist.core.db import create_engine, create_session_factory
from receptionist.core.logging import configure_logging
from receptionist.integrations.messaging.factory import create_sms_sender
from receptionist.jobs.expire_holds import expire_holds
from receptionist.jobs.guests import remove_guest_clinics
from receptionist.jobs.messages import queue_reminders, send_messages
from receptionist.jobs.system import ping

_settings = get_settings()


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging(_settings)
    ctx["settings"] = _settings
    ctx["engine"] = create_engine(_settings)
    ctx["sessions"] = create_session_factory(ctx["engine"])
    ctx["sms_sender"] = create_sms_sender(_settings)


async def shutdown(ctx: dict[str, Any]) -> None:
    await ctx["sms_sender"].aclose()
    await ctx["engine"].dispose()


class WorkerSettings:
    functions: ClassVar[list[Any]] = [ping]
    cron_jobs: ClassVar[list[Any]] = [
        cron(expire_holds, second={0, 30}, unique=True),
        # Every 10 seconds, so a patient's confirmation arrives while they are still on the line.
        cron(send_messages, second=set(range(0, 60, 10)), unique=True),
        cron(queue_reminders, minute=set(range(0, 60, 5)), second=15, unique=True),
        cron(remove_guest_clinics, minute={7, 37}, second=45, unique=True),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(_settings.redis_url.get_secret_value())
    # Lets `arq --check receptionist.worker.WorkerSettings` act as a health probe.
    health_check_interval = 30
