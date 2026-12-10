"""When a hosted Crew's next scheduled job runs, reported to its server.

A Private Shared Crews server stops an idle Crew (``idle_stop_minutes``), and on
Kubernetes a stopped Crew is no Job at all, so nothing in the Crew is left to
fire its cron jobs. The Crew therefore tells its server when the next one is
due, and the server starts the Crew again shortly before then and keeps it
running while a run is due (``private_crews.sandboxes.orchestrator``,
"Schedules"). This module is the Crew's half:

* :class:`ScheduleReporter` reads the gateway's cron service
  (``CronService.next_wake_at``) every :data:`CHECK_SECONDS` and sends it to the
  server that launched the Crew (``POST <KIROCREW_PRIVATE_CREWS_URL>/cps``,
  operation :data:`REPORT_TARGET`, the crew key as bearer) when it changed, and
  hourly. ``nextWakeAt`` is a UNIX time, or ``null`` when no enabled job will run.
* It runs only on a Crew whose launch names its server
  (``hosted_sign_in.hosting``); nothing else ever reports.

The time is a hint the server uses to start the Crew; it grants nothing. A Crew
that reports a wrong time only starts early or misses its own run.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from typing import Any, Awaitable, Callable, Mapping, Optional

logger = logging.getLogger(__name__)

REPORT_TARGET = "KiroControlPlaneBearerService.ReportCrewSchedule"
CHECK_SECONDS = 60.0
RESEND_SECONDS = 3600.0
_REQUEST_TIMEOUT_SECONDS = 10.0


def _key() -> str:
    from kiro_crew.hosted_credentials import _crew_key

    return _crew_key()


async def _post(server_url: str, key: str, next_wake_at: Optional[float]) -> bool:
    import aiohttp

    from kiro_crew.relay_client.lease import AWS_JSON_CONTENT_TYPE

    headers = {
        "Authorization": f"Bearer {key}",
        "TokenType": "API_KEY",
        "X-Amz-Target": REPORT_TARGET,
        "Content-Type": AWS_JSON_CONTENT_TYPE,
    }
    body = json.dumps({"nextWakeAt": None if next_wake_at is None else int(next_wake_at)})
    timeout = aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(
            server_url + "/cps", data=body, headers=headers, allow_redirects=False
        ) as answer:
            return answer.status == 200


def _normal(value: Optional[float]) -> Optional[float]:
    if value is None or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(int(value))


class ScheduleReporter:
    """Reports the cron service's next wake to the Crew's server when it changes."""

    def __init__(
        self,
        server_url: str,
        read: Callable[[], Optional[float]],
        *,
        key: Callable[[], str] = _key,
        send: Callable[[str, str, Optional[float]], Awaitable[bool]] = _post,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._url = server_url.rstrip("/")
        self._read = read
        self._key = key
        self._send = send
        self._monotonic = monotonic
        self._sleep = sleep
        self._sent: Any = object()
        self._sent_at = 0.0

    async def check_once(self) -> bool:
        """Read the next wake and send it when it changed or is due; whether it was sent."""
        try:
            value = _normal(self._read())
        except Exception:  # noqa: BLE001 - the cron service may still be starting
            logger.debug("reading the next scheduled run failed", exc_info=True)
            return False
        now = self._monotonic()
        if value == self._sent and now - self._sent_at < RESEND_SECONDS:
            return False
        key = await asyncio.to_thread(self._key)
        if not key:
            return False
        try:
            sent = await self._send(self._url, key, value)
        except Exception:  # noqa: BLE001 - retried at the next check
            logger.debug("reporting the Crew's next scheduled run failed", exc_info=True)
            return False
        if sent:
            self._sent, self._sent_at = value, now
        return sent

    async def run(self) -> None:
        while True:
            await self.check_once()
            await self._sleep(CHECK_SECONDS)


_task: Optional["asyncio.Task[None]"] = None


def start(
    crons: Any, environ: Optional[Mapping[str, str]] = None
) -> Optional["asyncio.Task[None]"]:
    """Start reporting ``crons``' next wake on a hosted Crew; ``None`` elsewhere."""
    global _task
    from kiro_crew.hosted_sign_in import hosting

    host = hosting(environ)
    read = getattr(crons, "next_wake_at", None)
    if host is None or not callable(read) or (_task is not None and not _task.done()):
        return None
    reporter = ScheduleReporter(host.server_url, read)
    _task = asyncio.get_running_loop().create_task(reporter.run(), name="hosted-schedule-report")
    return _task


async def stop() -> None:
    global _task
    task, _task = _task, None
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001
        logger.debug("the schedule reporter ended with an error", exc_info=True)


__all__ = ["REPORT_TARGET", "ScheduleReporter", "start", "stop"]
