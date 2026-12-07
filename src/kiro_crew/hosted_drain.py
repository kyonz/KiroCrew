"""A hosted Crew's drain: let running work finish before its sandbox stops.

A Crew a Private Shared Crews server launched (``kirocrew private-crews join``)
carries its drain bound in the launch environment (:data:`ENV_DRAIN_SECONDS`,
spec ``private-crews.md`` section 4). Two things ask it to drain:

* the server, before it stops or restarts the sandbox, through the relay's
  ``crew-drain`` extension frame: the relay client runs :meth:`HostedDrain.drain`
  and answers ``crew-drained`` with how it ended;
* SIGTERM, for a stop the server did not ask for (someone deleting the Pod, a
  runner shutting down): the gateway's signal handler calls
  :func:`begin_shutdown`, which drains and then sets the shutdown event. A
  drain that already ended (the server asked first) is not run twice, so the
  stop that follows it shuts down at once.

A drain holds the admission pause the dashboard restart takes
(:mod:`kiro_crew.restart_admission`), so it adds no second gate: no new turn
starts, a channel message is spooled as during an update, and a dashboard send
is answered 503 ``crew_restarting`` (:func:`refuse_send`), so the composer keeps
the text. Running turns, sub-agents, workflows and tasks
(``_in_flight_work_counts``, the census the update restart reads) run on; the
drain ends once none is left (``drained``) or the bound runs out (``timeout``).
Every connected dashboard sees the phase in a ``crew_restart`` frame
(:data:`FRAME`), sent again to a socket that connects meanwhile
(:func:`send_snapshot`).

A drain the server asked for that no stop follows reopens admission after
:data:`RELEASE_AFTER_SECONDS`: the server that asked may be gone, and a Crew
that refuses every turn for good is worse than one that serves again.

The clock and the sleeper are injected, so a test steps a drain without waiting.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Awaitable, Callable, Mapping, Optional

from aiohttp import web

logger = logging.getLogger(__name__)

#: The launch environment's drain bound, in seconds; set by the server's sandbox
#: backends (``private_crews.sandboxes.base.launch_env``). Unset or 0: no drain.
ENV_DRAIN_SECONDS = "KIROCREW_PRIVATE_CREWS_DRAIN_SECONDS"
#: The longest drain any ask may hold the Crew for: a day.
MAX_DRAIN_SECONDS = 86400
#: The dashboard frame that carries the phase.
FRAME = "crew_restart"
PHASE_IDLE = ""
#: Admission is closed and running work is finishing.
PHASE_DRAINING = "draining"
#: The work finished (or its bound ran out); the stop comes next.
PHASE_RESTARTING = "restarting"
OUTCOME_DRAINED = "drained"
OUTCOME_TIMEOUT = "timeout"
#: ``_update_pause_holder`` while a drain owns the admission pause.
HOLDER = "hosted_drain"
#: How often the census is read while work runs.
POLL_SECONDS = 1.0
#: After a server-asked drain ends with no stop, admission reopens this much later.
RELEASE_AFTER_SECONDS = 300.0
#: What a dashboard send is answered while the Crew drains.
REFUSAL_CODE = "crew_restarting"
REFUSAL_RETRY_AFTER_SECONDS = 10
#: What follows the drain, for the dashboard's wording (the relay frame's reasons).
REASON_RESTART = "restart"
REASON_STOP = "stop"

Sleep = Callable[[float], Awaitable[None]]


def configured_seconds(environ: Optional[Mapping[str, str]] = None) -> int:
    """The launch environment's drain bound, 0 when unset or not a whole number."""
    raw = (os.environ if environ is None else environ).get(ENV_DRAIN_SECONDS, "").strip()
    if not raw.isdigit():
        return 0
    return min(int(raw), MAX_DRAIN_SECONDS)


class HostedDrain:
    """One gateway's drain. At most one runs; a second ask joins it."""

    def __init__(
        self,
        orchestrator: Any,
        state: Any,
        *,
        bound_seconds: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        poll_seconds: float = POLL_SECONDS,
        release_after: float = RELEASE_AFTER_SECONDS,
    ) -> None:
        self.orchestrator = orchestrator
        self.state = state
        self.bound_seconds = bound_seconds
        self._clock = clock
        self._sleep = sleep
        self._poll = poll_seconds
        self._release_after = release_after
        self.phase = PHASE_IDLE
        self.reason = REASON_STOP
        self.outcome = ""
        self._deadline = 0.0
        self._task: Optional[asyncio.Task[str]] = None
        self._release: Optional[asyncio.Task[None]] = None
        #: Whether this drain took the admission pause, and so must give it back.
        self._owns_pause = False

    # -- what the dashboard reads -------------------------------------------------------
    def refuses_sends(self) -> bool:
        return self.phase != PHASE_IDLE

    def payload(self) -> dict[str, Any]:
        """The ``crew_restart`` frame's data: the phase, what follows it and, while
        draining, the time left."""
        data: dict[str, Any] = {"phase": self.phase, "reason": self.reason}
        if self.phase == PHASE_DRAINING:
            data["remaining_seconds"] = max(0, int(self._deadline - self._clock() + 0.999))
        return data

    # -- the drain ----------------------------------------------------------------------
    async def drain(self, seconds: int, reason: str = REASON_STOP) -> str:
        """Drain for at most *seconds* (and the launch bound); ``drained`` or ``timeout``.

        *reason* (``restart`` or ``stop``) is what the dashboard says follows;
        the first ask's reason stands, unless a later one says the Crew restarts.
        Shielded: a caller cancelled while it waits (a relay connection that
        ended) leaves the drain running for the next one to join.
        """
        if reason == REASON_RESTART and self.reason != REASON_RESTART:
            self.reason = REASON_RESTART
            if self._task is not None:
                self._set_phase(self.phase)
        task = self._start(seconds)
        return await asyncio.shield(task)

    def ended(self) -> bool:
        """Whether a drain ran to its end in this process (its outcome is known)."""
        return bool(self.outcome)

    def _start(self, seconds: int) -> "asyncio.Task[str]":
        if self._task is None:
            bound = max(0, min(int(seconds), self.bound_seconds))
            self._task = asyncio.get_running_loop().create_task(
                self._run(bound), name="hosted-crew-drain"
            )
        return self._task

    async def _run(self, seconds: int) -> str:
        self._deadline = self._clock() + seconds
        await self._close_admission()
        self._set_phase(PHASE_DRAINING)
        logger.info("Hosted Crew draining: running work has %d s to finish", seconds)
        while True:
            turns, background = self._census()
            if turns + background == 0:
                outcome = OUTCOME_DRAINED
                break
            if self._clock() >= self._deadline:
                outcome = OUTCOME_TIMEOUT
                logger.warning(
                    "Hosted Crew drain ran out with %d turns and %d background jobs running",
                    turns,
                    background,
                )
                break
            await self._sleep(min(self._poll, max(0.0, self._deadline - self._clock())))
        self.outcome = outcome
        self._set_phase(PHASE_RESTARTING)
        logger.info("Hosted Crew drain ended: %s", outcome)
        return outcome

    def _census(self) -> tuple[int, int]:
        counts = getattr(self.orchestrator, "_in_flight_work_counts", None)
        if not callable(counts):
            return 0, 0
        try:
            turns, background = counts()
        except Exception:
            # A census that cannot be read keeps the drain waiting, toward its bound.
            logger.warning("Hosted Crew drain could not read the work census", exc_info=True)
            return 1, 0
        return int(turns), int(background)

    async def _close_admission(self) -> None:
        orchestrator = self.orchestrator
        sessions = getattr(orchestrator, "sessions", None)
        if sessions is None or getattr(orchestrator, "_update_pause_holder", None) is not None:
            # Someone else's pause (an update or a restart) already refuses new turns.
            return
        try:
            paused = await sessions.pause_turn_admission_for_update()
        except Exception:
            logger.exception("Hosted Crew drain could not pause turn admission")
            return
        if paused and getattr(orchestrator, "_update_pause_holder", None) is None:
            orchestrator._update_pause_holder = HOLDER
            self._owns_pause = True

    def _set_phase(self, phase: str) -> None:
        self.phase = phase
        broadcast = getattr(self.state, "broadcast_ws", None)
        if callable(broadcast):
            try:
                broadcast(FRAME, self.payload())
            except Exception:
                logger.debug("crew_restart frame not broadcast", exc_info=True)

    # -- after a drain the server asked for ----------------------------------------------
    def arm_release(self) -> None:
        """Reopen admission :data:`RELEASE_AFTER_SECONDS` from now unless a stop came first."""
        if self._release is None:
            self._release = asyncio.get_running_loop().create_task(
                self._release_later(), name="hosted-crew-drain-release"
            )

    async def _release_later(self) -> None:
        from kiro_crew import shutdown_event

        await self._sleep(self._release_after)
        if shutdown_event.is_set():
            return
        logger.warning("Hosted Crew drained but was not stopped; admitting turns again")
        await self.reopen()

    async def reopen(self) -> None:
        """Give admission back and clear the phase: the Crew serves as before."""
        if self._owns_pause and self.orchestrator._update_pause_holder == HOLDER:
            from kiro_crew import restart_admission

            await restart_admission.release_restart(self.orchestrator)
        self._owns_pause = False
        self._task = None
        self._release = None
        self.outcome = ""
        self.reason = REASON_STOP
        self._set_phase(PHASE_IDLE)


def drain_of(state: Any) -> Optional[HostedDrain]:
    drain = getattr(state, "_hosted_drain", None) if state is not None else None
    return drain if isinstance(drain, HostedDrain) else None


def wire(state: Any, orchestrator: Any, environ: Optional[Mapping[str, str]] = None) -> None:
    """Give a hosted Crew's dashboard state its drain; nothing for any other gateway."""
    seconds = configured_seconds(environ)
    state._hosted_drain = (
        HostedDrain(orchestrator, state, bound_seconds=seconds) if seconds else None
    )


def relay_handler(state: Any) -> Optional[Callable[[int, str], Awaitable[str]]]:
    """What the relay client runs on ``crew-drain``: drain, then arm the release."""
    if not configured_seconds():
        return None

    async def handle(seconds: int, reason: str) -> str:
        drain = drain_of(state)
        if drain is None:
            # Asked before the gateway wired its drain: nothing runs yet.
            return OUTCOME_DRAINED
        outcome = await drain.drain(seconds, reason)
        drain.arm_release()
        return outcome

    return handle


def begin_shutdown(state: Any, stop: Callable[[], None]) -> bool:
    """On SIGTERM: drain first, then call *stop*. ``False`` when there is nothing to drain.

    ``False`` (no drain wired, or one already ended) leaves the signal to the
    plain shutdown.
    """
    drain = drain_of(state)
    if drain is None or drain.ended():
        return False

    async def drain_then_stop() -> None:
        try:
            await drain.drain(drain.bound_seconds)
        finally:
            stop()

    asyncio.get_running_loop().create_task(drain_then_stop(), name="hosted-crew-sigterm-drain")
    return True


def refuse_send(request: web.Request) -> Optional[web.Response]:
    """503 ``crew_restarting`` for a chat send while the Crew drains, else ``None``."""
    drain = drain_of(request.app.get("state"))
    if drain is None or not drain.refuses_sends():
        return None
    response = web.json_response(
        {
            "error": "This Crew is restarting. Your message was not sent; "
            "send it again once the Crew is back.",
            "code": REFUSAL_CODE,
        },
        status=503,
    )
    response.headers["Retry-After"] = str(REFUSAL_RETRY_AFTER_SECONDS)
    return response


async def send_snapshot(ws: Any, state: Any) -> None:
    """Tell a socket that connects mid-drain what phase the Crew is in."""
    drain = drain_of(state)
    if drain is None or drain.phase == PHASE_IDLE:
        return
    import json

    await ws.send_str(json.dumps({"type": FRAME, "data": drain.payload()}))
