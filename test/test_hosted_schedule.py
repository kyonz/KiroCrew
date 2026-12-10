"""A hosted Crew reports when its next cron job runs (``kiro_crew.hosted_schedule``).

The reporter's decisions are checked with an injected send and clock; the wire
is checked end to end against the Private Shared Crews server's ``/cps`` on
loopback, so the Crew's half and the server's half agree on the operation.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import pytest
from private_crews_relay_helpers import Clock, RelayServer, add_member, relay_context, running_crew

from kiro_crew import hosted_schedule
from kiro_crew.hosted_schedule import RESEND_SECONDS, ScheduleReporter

pytestmark = pytest.mark.asyncio


class Sent:
    def __init__(self) -> None:
        self.values: list[Optional[float]] = []
        self.ok = True

    async def __call__(self, url: str, key: str, value: Optional[float]) -> bool:
        assert url == "https://crews.example.com" and key == "pck_key"
        self.values.append(value)
        return self.ok


async def test_a_change_is_sent_once_and_again_hourly() -> None:
    now = [0.0]
    wake: list[Optional[float]] = [1_800_000_123.7]
    sent = Sent()
    reporter = ScheduleReporter(
        "https://crews.example.com/",
        lambda: wake[0],
        key=lambda: "pck_key",
        send=sent,
        monotonic=lambda: now[0],
    )
    assert await reporter.check_once()
    assert not await reporter.check_once()
    assert sent.values == [1_800_000_123.0]

    wake[0] = None  # the last job was removed
    assert await reporter.check_once()
    now[0] += RESEND_SECONDS
    assert await reporter.check_once()
    assert sent.values == [1_800_000_123.0, None, None]


async def test_a_failed_send_is_tried_again_at_the_next_check() -> None:
    sent = Sent()
    sent.ok = False
    reporter = ScheduleReporter(
        "https://crews.example.com", lambda: 5.0, key=lambda: "pck_key", send=sent
    )
    assert not await reporter.check_once()
    sent.ok = True
    assert await reporter.check_once()
    assert sent.values == [5.0, 5.0]


async def test_no_key_and_a_failing_read_send_nothing() -> None:
    sent = Sent()

    def broken() -> Optional[float]:
        raise RuntimeError("cron service starting")

    assert not await ScheduleReporter(
        "https://crews.example.com", broken, key=lambda: "pck_key", send=sent
    ).check_once()
    assert not await ScheduleReporter(
        "https://crews.example.com", lambda: 5.0, key=lambda: "", send=sent
    ).check_once()
    assert sent.values == []


async def test_only_a_hosted_crew_reports() -> None:
    class Crons:
        def next_wake_at(self) -> Optional[float]:
            return None

    assert hosted_schedule.start(Crons(), environ={}) is None


async def test_the_report_reaches_the_server_that_launched_the_crew(tmp_path: Path) -> None:
    clock = Clock()
    async with RelayServer(relay_context(tmp_path, clock)) as server:
        store = server.ctx.store
        crew = running_crew(store, add_member(store, "owner"))
        key = store.rotate_crew_key(crew.id)
        run_at = clock.now + 600
        reporter = ScheduleReporter(server.base, lambda: run_at, key=lambda: key)
        assert await reporter.check_once()
        held = store.crew(crew.id)
        assert held is not None and held.next_wake_at == int(run_at)
