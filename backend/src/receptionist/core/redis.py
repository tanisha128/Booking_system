"""Redis client factory (API process). The arq worker manages its own pool."""

from redis.asyncio import Redis

from receptionist.core.config import Settings

_SOCKET_TIMEOUT_SECONDS = 1.0


def create_redis(settings: Settings) -> Redis:
    client: Redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        decode_responses=True,
        socket_timeout=_SOCKET_TIMEOUT_SECONDS,
        socket_connect_timeout=_SOCKET_TIMEOUT_SECONDS,
    )
    return client
