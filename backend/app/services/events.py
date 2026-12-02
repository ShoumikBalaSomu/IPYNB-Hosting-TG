"""In-memory and optional Redis Pub/Sub event bus for live WebSocket and SSE streams."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


class EventBus:
    """Fan-out async pub/sub bus with bounded per-subscriber queues."""

    def __init__(self, redis_url: str = "", max_queue_size: int = 500) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self._max_queue_size = max_queue_size
        self._redis_url = redis_url.strip()
        self._redis_client: Any = None
        self._lock = asyncio.Lock()

    async def init_redis(self) -> None:
        """Connect optional Redis publisher if REDIS_URL is configured."""
        if not self._redis_url:
            return
        try:
            import redis.asyncio as aioredis

            client = aioredis.from_url(self._redis_url, decode_responses=True)
            await client.ping()
            self._redis_client = client
            logger.info("Connected EventBus to Redis.")
        except Exception as exc:
            logger.warning("Redis unavailable (%s); continuing with in-memory EventBus.", exc)
            self._redis_client = None

    async def close(self) -> None:
        """Close optional Redis connection."""
        if self._redis_client is not None:
            with contextlib.suppress(Exception):
                await self._redis_client.aclose()
            self._redis_client = None

    async def publish(self, channel: str, event_type: str, data: dict[str, Any]) -> None:
        """Broadcast an event payload to all active subscribers of `channel`."""
        payload = {
            "channel": channel,
            "event": event_type,
            "data": data,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        async with self._lock:
            queues = list(self._subscribers.get(channel, ()))

        for queue in queues:
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(payload)

        if self._redis_client is not None:
            try:
                await self._redis_client.publish(f"ipynb:{channel}", json.dumps(payload))
            except Exception as exc:
                logger.debug("Redis publish skipped: %s", exc)

    @asynccontextmanager
    async def subscribe(self, channel: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        """Subscribe to a channel and guarantee queue cleanup on disconnect."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        async with self._lock:
            self._subscribers[channel].add(queue)
        try:
            yield queue
        finally:
            async with self._lock:
                subs = self._subscribers.get(channel)
                if subs is not None:
                    subs.discard(queue)
                    if not subs:
                        self._subscribers.pop(channel, None)


_event_bus: EventBus | None = None


def get_event_bus(redis_url: str = "") -> EventBus:
    """Return process-wide EventBus singleton."""
    global _event_bus
    if _event_bus is None:
        _event_bus = EventBus(redis_url=redis_url)
    return _event_bus


def reset_event_bus() -> None:
    """Reset EventBus singleton (useful in test isolation)."""
    global _event_bus
    _event_bus = None
