"""Registered runners, server side: the backend and the runner HTTP API.

A runner is a machine the organization runs ``kirocrew private-crews runner`` on
(:mod:`~kiro_crew.private_crews.sandboxes.runner_agent`). It registers once with a
one-time registration token an admin minted, gets its own runner token (shown
once, stored as a digest), and then long-polls ``POST /runner/v1/poll`` for work:
``start``, ``stop`` or ``delete`` one Crew's sandbox. It answers with
``POST /runner/v1/report``, and every poll and report carries what it observes of
each Crew it holds, which is what :meth:`RunnerBackend.status` reads.

Placement is sticky: a Crew's data volume lives on the runner that first started
it, so later starts go back there. A new Crew goes to the least-loaded active
runner whose labels include every label the profile asks for, seen within
:data:`ONLINE_SECONDS`, with room under its capacity.

A runner with ``isolation: process`` serves one Crew for good. Its Crews run as
the runner's own operating system user, so each could read the runner token in
the runner's state file and every other Crew's data home, and the runner token
receives the secrets of every Crew placed on the runner. The first process Crew
placed on a runner that holds no other Crew dedicates it
(:data:`~kiro_crew.private_crews.store.RUNNER_PROCESS_CREW`, kept in the
runner's ``info`` by the server, never by what the runner reports), and no other
Crew of any profile is placed there afterwards, so a runner token a Crew's
agent read reaches that Crew's own work alone.

The work queue never holds a secret. A ``start`` carries the public launch
environment; the crew key is minted, and the profile's secret references and
the Crew's identity (:func:`~kiro_crew.private_crews.run_as.identity_env`)
resolved, only when the runner claims the work, and travel in that one poll
answer (``secrets``) alone.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from typing import Any, Optional, Sequence

from aiohttp import web

from kiro_crew.private_crews import run_as as run_as_identity
from kiro_crew.private_crews.config import ConfigError, SandboxProfile
from kiro_crew.private_crews.context import ServerContext
from kiro_crew.private_crews.sandboxes.base import (
    SANDBOX_FAILED,
    SANDBOX_MISSING,
    SANDBOX_PROVISIONING,
    SANDBOX_STARTING,
    SANDBOX_STATES,
    SANDBOX_STOPPED,
    SANDBOX_STOPPING,
    LaunchSpec,
    SandboxError,
    SandboxReport,
    sandbox_name,
    secret_launch_env,
    short_detail,
)
from kiro_crew.private_crews.store import (
    RUNNER_PROCESS_CREW,
    Crew,
    Runner,
    RunnerWork,
    StoreError,
)
from kiro_crew.stream_capped_read import read_capped

#: A runner not heard from for longer is offline: nothing new is placed on it.
ONLINE_SECONDS = 90.0
#: The longest one poll waits for work before answering with none.
LONG_POLL_SECONDS = 25.0
#: The largest request body the runner API reads.
BODY_MAX_BYTES = 256 * 1024
#: Crews one runner may report on in one call.
OBSERVED_MAX = 1000
#: Crews whose status one store call reads in a batch.
STATUS_CHUNK = 200
#: Polls one work item is handed to before a runner that keeps losing it fails it.
MAX_WORK_CLAIMS = 3

ISOLATION_CONTAINER = "container"
ISOLATION_PROCESS = "process"

ACTION_START = "start"
ACTION_STOP = "stop"
ACTION_DELETE = "delete"
ACTIONS = (ACTION_START, ACTION_STOP, ACTION_DELETE)

REGISTER_PATH = "/runner/v1/register"
POLL_PATH = "/runner/v1/poll"
REPORT_PATH = "/runner/v1/report"

_RUNNER_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
_LABEL_RE = re.compile(r"[a-z0-9][a-z0-9._=-]{0,62}")
_CREW_ID_KEY_RE = re.compile(r"c-[a-z2-7]{20}")
MAX_LABELS = 32
MAX_CAPACITY = 256
_PENDING = ("queued", "claimed")


class RunnerQueue:
    """Wakes a runner's long poll the moment work is queued for it."""

    def __init__(self) -> None:
        self._events: dict[str, asyncio.Event] = {}

    def _event(self, runner_id: str) -> asyncio.Event:
        event = self._events.get(runner_id)
        if event is None:
            event = self._events[runner_id] = asyncio.Event()
        return event

    def notify(self, runner_id: str) -> None:
        self._event(runner_id).set()

    def arm(self, runner_id: str) -> None:
        """Forget earlier notifications: called just before the queue is read."""
        self._event(runner_id).clear()

    async def wait(self, runner_id: str, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self._event(runner_id).wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
        return True


def _latest(work: list[RunnerWork]) -> Optional[RunnerWork]:
    """The newest work item that still means something (a superseded one does not)."""
    for item in work:
        if item.state == "failed" and item.result.get("error") == "superseded":
            continue
        return item
    return None


class RunnerBackend:
    """The ``runner`` sandbox backend."""

    name = "runner"

    def __init__(self, ctx: ServerContext, queue: RunnerQueue) -> None:
        self.ctx = ctx
        self.queue = queue

    # -- placement -------------------------------------------------------------------
    def _online(self, runner: Runner) -> bool:
        return runner.status == "active" and self.ctx.clock() - runner.last_seen_at <= (
            ONLINE_SECONDS
        )

    def _pick(self, profile: SandboxProfile, crew: Crew) -> Optional[Runner]:
        store = self.ctx.store
        wanted = set(profile.settings.get("labels") or ())
        isolation = profile.settings.get("isolation") or ISOLATION_CONTAINER
        load = store.runner_load()
        placed = store.runner_crews() if isolation == ISOLATION_PROCESS else {}
        best: Optional[tuple[float, str, Runner]] = None
        for runner in store.runners():
            if not self._online(runner) or not wanted <= set(runner.labels):
                continue
            dedicated = runner.info.get(RUNNER_PROCESS_CREW)
            if dedicated and dedicated != crew.id:
                continue
            agent = runner.info.get("agent")
            reported = agent.get("isolation") if isinstance(agent, dict) else None
            if reported and reported != isolation:
                continue
            if isolation == ISOLATION_PROCESS and placed.get(runner.id, set()) - {crew.id}:
                continue
            held = load.get(runner.id, 0)
            if held >= runner.capacity:
                continue
            rank = (held / runner.capacity, runner.name, runner)
            if best is None or rank[:2] < best[:2]:
                best = rank
        return best[2] if best else None

    def _placed(self, crew: Crew) -> Optional[Runner]:
        runner_id = (
            crew.sandbox.get("runner_id") if crew.sandbox.get("backend") == "runner" else None
        )
        if not isinstance(runner_id, str):
            return None
        return self.ctx.store.runner(runner_id)

    def _enqueue(self, runner: Runner, crew: Crew, action: str, payload: dict[str, Any]) -> int:
        work_id = self.ctx.store.enqueue_work(runner.id, crew.id, action, payload)
        self.queue.notify(runner.id)
        return work_id

    @staticmethod
    def _ref(runner: Runner, crew: Crew) -> dict[str, Any]:
        return {"backend": "runner", "runner_id": runner.id, "name": sandbox_name(crew.id)}

    # -- the backend -----------------------------------------------------------------
    async def ensure_running(
        self, crew: Crew, profile: SandboxProfile, launch: LaunchSpec
    ) -> SandboxReport:
        return await self.ctx.store.call(self._ensure_running, crew, profile, launch)

    def _ensure_running(
        self, crew: Crew, profile: SandboxProfile, launch: LaunchSpec
    ) -> SandboxReport:
        runner = self._placed(crew)
        if runner is not None and runner.status != "active":
            runner = None
        if runner is None:
            runner = self._pick(profile, crew)
            if runner is not None and (
                profile.settings.get("isolation") == ISOLATION_PROCESS
                and not self.ctx.store.dedicate_runner(runner.id, crew.id)
            ):
                runner = None
            if runner is None:
                labels = ", ".join(profile.settings.get("labels") or ()) or "any"
                isolation = profile.settings.get("isolation") or "container"
                return SandboxReport(
                    SANDBOX_PROVISIONING,
                    f"waiting for an online {isolation}-isolation runner with room"
                    f" and the labels: {labels}",
                )
        latest = _latest(self.ctx.store.work_for_crew(crew.id, limit=5))
        if latest is not None and latest.action == ACTION_START and latest.state in _PENDING:
            return SandboxReport(SANDBOX_PROVISIONING, f"queued on runner {runner.name}")
        payload = {
            "name": sandbox_name(crew.id),
            "profile_id": profile.id,
            "image": launch.image,
            "env": dict(launch.env),
            "isolation": profile.settings.get("isolation") or ISOLATION_CONTAINER,
            "resources": {"cpu": launch.cpu, "memory": launch.memory, "disk": launch.disk},
        }
        self._enqueue(runner, crew, ACTION_START, payload)
        detail = f"queued on runner {runner.name}"
        if not self._online(runner):
            detail = f"waiting for runner {runner.name}, which holds this Crew's data, to come back"
        return SandboxReport(SANDBOX_PROVISIONING, detail, self._ref(runner, crew))

    async def ensure_stopped(self, crew: Crew, profile: SandboxProfile) -> SandboxReport:
        return await self.ctx.store.call(self._ensure_stopped, crew)

    def _ensure_stopped(self, crew: Crew) -> SandboxReport:
        runner = self._placed(crew)
        if runner is None:
            return SandboxReport(SANDBOX_MISSING)
        latest = _latest(self.ctx.store.work_for_crew(crew.id, limit=5))
        if latest is not None and latest.action in (ACTION_STOP, ACTION_DELETE):
            if latest.state in _PENDING:
                return SandboxReport(SANDBOX_STOPPING, f"runner {runner.name} is stopping it")
            if latest.state == "done":
                return SandboxReport(SANDBOX_STOPPED)
        observed = self._observed(runner, crew)
        pending_start = (
            latest is not None and latest.action == ACTION_START and latest.state in _PENDING
        )
        if observed["state"] in (SANDBOX_MISSING, SANDBOX_STOPPED) and not pending_start:
            return SandboxReport(SANDBOX_STOPPED)
        self._enqueue(runner, crew, ACTION_STOP, {"name": sandbox_name(crew.id)})
        return SandboxReport(SANDBOX_STOPPING, f"runner {runner.name} is stopping it")

    async def destroy(self, crew: Crew, profile: SandboxProfile) -> None:
        def run() -> None:
            runner = self._placed(crew)
            if runner is not None:
                self._enqueue(runner, crew, ACTION_DELETE, {"name": sandbox_name(crew.id)})

        await self.ctx.store.call(run)

    async def status(self, crew: Crew, profile: SandboxProfile) -> SandboxReport:
        return await self.ctx.store.call(self._status, crew)

    async def statuses(
        self, crews: Sequence[Crew], profile: SandboxProfile
    ) -> dict[str, SandboxReport]:
        """Every Crew's sandbox, reading each runner (and what it reported) once."""

        store = self.ctx.store
        runners = {r.id: r for r in await store.call(store.runners)}

        def read(chunk: Sequence[Crew]) -> dict[str, SandboxReport]:
            return {crew.id: self._status(crew, runners) for crew in chunk}

        reports: dict[str, SandboxReport] = {}
        for start in range(0, len(crews), STATUS_CHUNK):
            # A chunk at a time, so a pass over many Crews never holds the event loop.
            reports.update(await store.call(read, crews[start : start + STATUS_CHUNK]))
            await asyncio.sleep(0)
        return reports

    def _status(self, crew: Crew, runners: Optional[dict[str, Runner]] = None) -> SandboxReport:
        if runners is None:
            runner = self._placed(crew)
        else:
            runner_id = crew.sandbox.get("runner_id")
            runner = (
                runners.get(runner_id)
                if crew.sandbox.get("backend") == "runner" and isinstance(runner_id, str)
                else None
            )
        if runner is None:
            return SandboxReport(SANDBOX_MISSING)
        latest = _latest(self.ctx.store.work_for_crew(crew.id, limit=5))
        if latest is not None and not (latest.state == "claimed" and not self._online(runner)):
            # Work an offline runner holds waits for it to come back and poll.
            if latest.state in _PENDING:
                if latest.action == ACTION_START:
                    verb = "queued on" if latest.state == "queued" else "starting on"
                    return SandboxReport(SANDBOX_PROVISIONING, f"{verb} runner {runner.name}")
                return SandboxReport(SANDBOX_STOPPING, f"runner {runner.name} is stopping it")
            if latest.state == "failed" and latest.action == ACTION_START:
                reason = latest.result.get("detail") or latest.result.get("error") or ""
                return SandboxReport(SANDBOX_FAILED, reason or "the runner could not start it")
        if not self._online(runner):
            return SandboxReport(SANDBOX_STARTING, f"runner {runner.name} is offline")
        observed = self._observed(runner, crew)
        return SandboxReport(observed["state"], observed["detail"])

    @staticmethod
    def _observed(runner: Runner, crew: Crew) -> dict[str, str]:
        crews = runner.info.get("crews")
        seen = crews.get(crew.id) if isinstance(crews, dict) else None
        if not isinstance(seen, dict):
            return {"state": SANDBOX_MISSING, "detail": ""}
        state = seen.get("state")
        if state not in SANDBOX_STATES:
            state = SANDBOX_MISSING
        return {"state": str(state), "detail": str(seen.get("detail") or "")}


# -- the runner API ---------------------------------------------------------------------


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response(
        {"error": {"code": code, "message": message}, "code": code}, status=status
    )


class _Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.response = _error(status, code, message)


async def _body(request: web.Request) -> dict[str, Any]:
    if (request.content_length or 0) > BODY_MAX_BYTES:
        raise _Refused(413, "too_large", "the request body is too large")
    raw = await read_capped(request.content, BODY_MAX_BYTES)
    if len(raw) > BODY_MAX_BYTES:
        raise _Refused(413, "too_large", "the request body is too large")
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _Refused(400, "invalid_json", "the request body is not JSON") from None
    if not isinstance(data, dict):
        raise _Refused(400, "invalid_json", "the request body must be an object")
    return data


def _bearer(request: web.Request) -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, value = header.partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


def _labels(raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > MAX_LABELS:
        raise _Refused(400, "invalid_labels", f"labels must be a list of at most {MAX_LABELS}")
    out = []
    for label in raw:
        value = label.strip().lower() if isinstance(label, str) else ""
        if not _LABEL_RE.fullmatch(value):
            raise _Refused(
                400, "invalid_labels", "a label is letters, digits, '.', '_', '=' or '-'"
            )
        out.append(value)
    return tuple(sorted(set(out)))


def _plain(raw: object, depth: int = 0) -> Any:
    """``raw`` limited to small plain JSON: what a runner says about itself."""
    if isinstance(raw, (bool, int, float)) or raw is None:
        return raw
    if isinstance(raw, str):
        return short_detail(raw)
    if depth >= 3:
        return None
    if isinstance(raw, list):
        return [_plain(v, depth + 1) for v in raw[:32]]
    if isinstance(raw, dict):
        return {short_detail(k)[:64]: _plain(v, depth + 1) for k, v in list(raw.items())[:32]}
    return None


def _observed_crews(raw: object) -> dict[str, dict[str, str]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for crew_id, seen in list(raw.items())[:OBSERVED_MAX]:
        if not isinstance(crew_id, str) or not _CREW_ID_KEY_RE.fullmatch(crew_id):
            continue
        if not isinstance(seen, dict) or seen.get("state") not in SANDBOX_STATES:
            continue
        out[crew_id] = {
            "state": str(seen["state"]),
            "detail": short_detail(seen.get("detail") or ""),
        }
    return out


class RunnerApi:
    """The three runner routes; see the module docstring."""

    def __init__(self, ctx: ServerContext, queue: RunnerQueue) -> None:
        self.ctx = ctx
        self.queue = queue
        self.long_poll_seconds = LONG_POLL_SECONDS

    def install(self, app: web.Application) -> None:
        app.router.add_post(REGISTER_PATH, self.register)
        app.router.add_post(POLL_PATH, self.poll)
        app.router.add_post(REPORT_PATH, self.report)

    async def _runner(self, request: web.Request) -> Runner:
        token = _bearer(request)
        store = self.ctx.store
        runner = await store.call(store.runner_for_token, token) if token else None
        if runner is None:
            raise _Refused(401, "unauthorized", "a valid runner token is required")
        return runner

    async def register(self, request: web.Request) -> web.StreamResponse:
        try:
            body = await _body(request)
            token = body.get("registration_token")
            name = body.get("name")
            capacity = body.get("capacity", 1)
            if not isinstance(token, str) or not token:
                raise _Refused(400, "invalid_request", "registration_token is required")
            if not isinstance(name, str) or not _RUNNER_NAME_RE.fullmatch(name):
                raise _Refused(
                    400, "invalid_name", "name is letters, digits, '.', '_' or '-' (64 at most)"
                )
            if (
                isinstance(capacity, bool)
                or not isinstance(capacity, int)
                or not 1 <= capacity <= MAX_CAPACITY
            ):
                raise _Refused(
                    400, "invalid_capacity", f"capacity is a whole number from 1 to {MAX_CAPACITY}"
                )
            labels = _labels(body.get("labels"))
            info = _plain(body.get("info")) if isinstance(body.get("info"), dict) else {}
        except _Refused as refused:
            return refused.response
        store = self.ctx.store
        try:
            runner, secret = await store.call(
                store.register_runner,
                token,
                name=name,
                labels=labels,
                capacity=capacity,
                info={"agent": info, "crews": {}},
            )
        except StoreError as exc:
            self.ctx.audit("runner", "runner.register_refused", "", name=name)
            return _error(403, exc.code, str(exc))
        self.ctx.audit("runner", "runner.register", runner.id, name=runner.name)
        return web.json_response(
            {
                "runner_id": runner.id,
                "runner_token": secret,
                "labels": list(runner.labels),
                "capacity": runner.capacity,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def poll(self, request: web.Request) -> web.StreamResponse:
        started = self.ctx.clock()
        try:
            runner = await self._runner(request)
            body = await _body(request)
        except _Refused as refused:
            return refused.response
        await self._seen(runner, body)
        await self._reclaim(runner, started)
        wait = body.get("wait", self.long_poll_seconds)
        if isinstance(wait, bool) or not isinstance(wait, (int, float)):
            wait = self.long_poll_seconds
        wait = max(0.0, min(float(wait), self.long_poll_seconds))
        store = self.ctx.store
        self.queue.arm(runner.id)
        claimed = await store.call(store.claim_work, runner.id)
        if not claimed and wait > 0:
            if await self.queue.wait(runner.id, wait):
                claimed = await store.call(store.claim_work, runner.id)
        items = []
        for work in claimed:
            item = await self._deliver(runner, work)
            if item is not None:
                items.append(item)
        return web.json_response({"work": items}, headers={"Cache-Control": "no-store"})

    async def report(self, request: web.Request) -> web.StreamResponse:
        try:
            runner = await self._runner(request)
            body = await _body(request)
        except _Refused as refused:
            return refused.response
        store = self.ctx.store
        results = body.get("results")
        finished = 0
        woken: list[str] = []
        for result in results if isinstance(results, list) else []:
            if not isinstance(result, dict):
                continue
            work_id, ok = result.get("id"), result.get("ok")
            if (
                isinstance(work_id, bool)
                or not isinstance(work_id, int)
                or not isinstance(ok, bool)
            ):
                continue
            detail = short_detail(result.get("detail") or "")
            outcome = {"detail": detail} if detail else {}
            done = await store.call(store.finish_work, runner.id, work_id, ok, outcome)
            if done is not None:
                finished += 1
                woken.append(done.crew_id)
                if not ok:
                    self.ctx.audit(
                        "runner:" + runner.id,
                        "runner.work_failed",
                        done.crew_id,
                        work=done.action,
                        detail=detail,
                    )
        await self._seen(runner, body)
        if self.ctx.orchestrator is not None:
            for crew_id in dict.fromkeys(woken):
                self.ctx.orchestrator.wake(crew_id)
        return web.json_response({"finished": finished})

    async def _reclaim(self, runner: Runner, started: float) -> None:
        """Requeue what the runner claimed before this poll and never reported.

        The runner agent reports every item of a poll before it polls again, so
        an item still claimed when the next poll starts was lost with its poll
        answer; left claimed, its Crew would wait on it forever.
        """
        store = self.ctx.store
        failed = await store.call(store.reclaim_lost_work, runner.id, started, MAX_WORK_CLAIMS)
        for work in failed:
            self.ctx.audit(
                "runner:" + runner.id, "runner.work_lost", work.crew_id, work=work.action
            )
            if self.ctx.orchestrator is not None:
                self.ctx.orchestrator.wake(work.crew_id)

    async def _seen(self, runner: Runner, body: dict[str, Any]) -> None:
        store = self.ctx.store
        info: dict[str, Any] = dict(runner.info)
        if "crews" in body:
            info["crews"] = _observed_crews(body.get("crews"))
        if isinstance(body.get("info"), dict):
            info["agent"] = _plain(body["info"])
        await store.call(store.runner_seen, runner.id, info)

    async def _deliver(self, runner: Runner, work: RunnerWork) -> Optional[dict[str, Any]]:
        """The poll answer for one claimed item; a ``start`` gets its secrets now."""
        item: dict[str, Any] = {
            "id": work.id,
            "crew_id": work.crew_id,
            "action": work.action,
            "payload": work.payload,
        }
        if work.action != ACTION_START:
            return item
        store = self.ctx.store
        crew = await store.call(store.crew, work.crew_id)
        if crew is None or crew.desired != "running":
            await store.call(store.finish_work, runner.id, work.id, False, {"error": "superseded"})
            return None
        profile = self.ctx.config.profile(str(work.payload.get("profile_id", "")))
        if profile is None:
            await store.call(
                store.finish_work,
                runner.id,
                work.id,
                False,
                {"detail": "the sandbox profile no longer exists"},
            )
            return None
        try:
            identity = await run_as_identity.resolve_identity(self.ctx, crew)
        except SandboxError as exc:
            await store.call(
                store.finish_work, runner.id, work.id, False, {"detail": short_detail(exc)}
            )
            return None
        key = await store.call(store.rotate_crew_key, crew.id)
        try:
            # A file: reference is a disk read: off the event loop.
            item["secrets"] = await asyncio.to_thread(secret_launch_env, profile, key, identity)
        except ConfigError as exc:
            with contextlib.suppress(Exception):
                await store.call(store.revoke_crew_key, crew.id)
            await store.call(
                store.finish_work, runner.id, work.id, False, {"detail": short_detail(exc)}
            )
            return None
        self.ctx.audit("runner:" + runner.id, "crew.key_delivered", crew.id)
        return item
