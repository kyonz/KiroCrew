"""Simulated Crews: each renews its lease on ``/cps`` and holds a relay host connection.

A faithful, lightweight stand-in for ``kiro_crew.relay_client``: the same lease
calls (``RenewCrewLease`` with the crew key, ``crewInstanceId``, ``leaseVersion``
and the ``relay`` object, at the answer's ``renewInSeconds``), the same host leg
(``hello`` with every feature, ``ready``, a ``token`` frame for each new host
token, a ping every 25 s, pongs), and a Crew web server behind it that answers:

* ``GET /api/...``: a small JSON body in one ``response`` frame;
* ``GET /events``: a server-sent event stream, one event every ``--sse-interval``
  seconds carrying the time it was sent, until the viewer goes;
* a WebSocket: one pushed message every ``--ws-interval`` seconds carrying its
  send time, and every message the viewer sends echoed back.

It also runs the registered runners the manifest names, long-polling
``/runner/v1/poll`` with what each runner holds, as ``runner_agent`` does.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import aiohttp
from common import PUBLIC_HOST, LoopLag, Recorder, raise_nofile, write_json

from kiro_crew.relay_client.lease import AWS_JSON_CONTENT_TYPE, RENEW_TARGET, TOKEN_TYPE_API_KEY
from kiro_crew.relay_client.protocol import (
    FEATURE_FLOW_CREDIT,
    FEATURE_REQUEST_CREDIT,
    FEATURE_WS_FLOW,
)

FEATURES = [FEATURE_FLOW_CREDIT, FEATURE_WS_FLOW, FEATURE_REQUEST_CREDIT]
API_BODY = json.dumps({"ok": True, "items": list(range(64)), "pad": "x" * 512})


class Sim:
    def __init__(self, args: argparse.Namespace, base: str, rec: Recorder, ramp: Recorder):
        self.args = args
        self.base = base
        self.rec = rec
        self.ramp = ramp
        self.session: Optional[aiohttp.ClientSession] = None
        self.stopping = asyncio.Event()
        self.rng = random.Random()

    def recorder(self) -> Recorder:
        return self.rec if time.time() >= self.rec.window_start else self.ramp

    async def renew(self, crew: dict[str, Any], body: dict[str, Any]) -> Optional[dict]:
        assert self.session is not None
        headers = {
            "Content-Type": AWS_JSON_CONTENT_TYPE,
            "X-Amz-Target": RENEW_TARGET,
            "Authorization": f"Bearer {crew['key']}",
            "TokenType": TOKEN_TYPE_API_KEY,
            "Host": PUBLIC_HOST,
        }
        rec = self.recorder()
        start = time.perf_counter()
        try:
            async with self.session.post(
                self.base + "/cps", data=json.dumps(body), headers=headers
            ) as resp:
                payload = await resp.json(content_type=None)
                if resp.status != 200:
                    rec.error("lease_renew", f"http {resp.status} {payload.get('__type')}")
                    return None
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            rec.error("lease_renew", type(exc).__name__)
            return None
        rec.ok("lease_renew", time.perf_counter() - start)
        return payload

    async def crew_life(self, crew: dict[str, Any], delay: float) -> None:
        await asyncio.sleep(delay)
        instance = str(uuid.uuid4())
        version: Optional[int] = None
        conn: Optional[HostConn] = None
        while not self.stopping.is_set():
            body: dict[str, Any] = {
                "crewInstanceId": instance,
                "name": f"loadtest-{crew['id']}",
                "crewVersion": "0.0.0-loadtest",
                "protocolVersion": "1",
                "hostKind": "CREW",
                "relay": {
                    "connectionStatus": "CONNECTED" if conn and conn.alive else "NOT_CONNECTED",
                    "endpointId": crew["endpoint"],
                },
                "connectedCount": 0,
            }
            if version is not None and conn is not None and conn.alive:
                body["leaseVersion"] = version
            answer = await self.renew(crew, body)
            wait = 10.0
            if answer is not None:
                version = answer.get("leaseVersion", version)
                wait = float(answer.get("renewInSeconds", 60))
                token = answer.get("hostToken")
                if conn is None or not conn.alive:
                    if token:
                        conn = HostConn(self, crew, token)
                        if not await conn.open():
                            conn = None
                            wait = 5.0 + self.rng.random() * 5
                elif token:
                    await conn.send({"type": "token", "token": token})
            try:
                await asyncio.wait_for(self.stopping.wait(), wait)
            except asyncio.TimeoutError:
                pass
        if conn is not None:
            await conn.close()

    async def runner_life(self, runner: dict[str, Any], delay: float) -> None:
        await asyncio.sleep(delay)
        assert self.session is not None
        crews = {cid: {"state": "running"} for cid in runner["crews"]}
        headers = {"Authorization": f"Bearer {runner['token']}", "Host": PUBLIC_HOST}
        while not self.stopping.is_set():
            body = {"crews": crews, "info": {"isolation": "container"}, "wait": 25}
            rec = self.recorder()
            try:
                async with self.session.post(
                    self.base + "/runner/v1/poll", json=body, headers=headers
                ) as resp:
                    data = await resp.json(content_type=None)
                    if resp.status != 200:
                        rec.error("runner_poll", f"http {resp.status}")
                        await asyncio.sleep(5)
                        continue
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                rec.error("runner_poll", type(exc).__name__)
                await asyncio.sleep(5)
                continue
            rec.count("runner_poll")
            results = [{"id": w["id"], "ok": True} for w in data.get("work", [])]
            if results:
                async with self.session.post(
                    self.base + "/runner/v1/report",
                    json={"results": results, "crews": crews},
                    headers=headers,
                ) as resp:
                    await resp.read()


class HostConn:
    """One Crew's host connection and the Crew web server behind it."""

    def __init__(self, sim: Sim, crew: dict[str, Any], token: str) -> None:
        self.sim = sim
        self.crew = crew
        self.token = token
        self.ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self.alive = False
        self.tasks: dict[int, asyncio.Task[None]] = {}
        self.pending: dict[int, dict[str, Any]] = {}
        self.reader: Optional[asyncio.Task[None]] = None
        self.pinger: Optional[asyncio.Task[None]] = None
        self.lock = asyncio.Lock()

    async def open(self) -> bool:
        sim = self.sim
        assert sim.session is not None
        rec = sim.recorder()
        start = time.perf_counter()
        try:
            self.ws = await sim.session.ws_connect(
                sim.base.replace("http", "ws") + "/_relay/host",
                headers={"Authorization": f"Bearer {self.token}", "Host": PUBLIC_HOST},
                autoping=True,
                heartbeat=None,
                max_msg_size=4 * 1024 * 1024,
            )
            await self.ws.send_str(
                json.dumps(
                    {"type": "hello", "protocolVersion": 1, "mode": "http", "features": FEATURES}
                )
            )
            msg = await self.ws.receive(timeout=30)
            ready = json.loads(msg.data) if msg.type == aiohttp.WSMsgType.TEXT else {}
            if ready.get("type") != "ready":
                rec.error("host_connect", f"no ready: {str(ready)[:40]}")
                await self.ws.close()
                return False
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            rec.error("host_connect", type(exc).__name__)
            return False
        rec.ok("host_connect", time.perf_counter() - start)
        self.alive = True
        self.reader = asyncio.create_task(self.read())
        self.pinger = asyncio.create_task(self.ping())
        return True

    async def send(self, frame: dict[str, Any]) -> None:
        if self.ws is None or self.ws.closed:
            return
        try:
            await self.ws.send_str(json.dumps(frame, separators=(",", ":")))
        except (ConnectionError, RuntimeError):
            pass

    async def ping(self) -> None:
        n = 0
        while True:
            await asyncio.sleep(25 + self.sim.rng.random())
            n += 1
            await self.send({"type": "ping", "nonce": f"c-{n}"})

    async def read(self) -> None:
        assert self.ws is not None
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                frame = json.loads(msg.data)
                await self.on_frame(frame)
        finally:
            self.alive = False
            for task in list(self.tasks.values()):
                task.cancel()
            if self.pinger is not None:
                self.pinger.cancel()
            code = self.ws.close_code
            if not self.sim.stopping.is_set():
                self.sim.recorder().error("host_disconnect", f"close {code}")

    async def on_frame(self, frame: dict[str, Any]) -> None:
        kind = frame.get("type")
        sid = int(frame.get("id") or 0)
        if kind == "ping":
            await self.send({"type": "pong", "nonce": frame.get("nonce", "")})
        elif kind == "request":
            self.pending[sid] = frame
        elif kind == "request-end":
            head = self.pending.pop(sid, None)
            if head is not None:
                self.tasks[sid] = asyncio.create_task(self.answer(sid, head))
        elif kind == "request-cancel":
            self.pending.pop(sid, None)
            task = self.tasks.pop(sid, None)
            if task is not None:
                task.cancel()
        elif kind == "ws-upgrade":
            self.tasks[sid] = asyncio.create_task(self.push_ws(sid))
        elif kind == "ws-frame":
            # The viewer's message comes straight back: its round trip is measured there.
            await self.send({"type": "ws-frame", "id": sid, "data": frame.get("data", "")})
        elif kind == "ws-close":
            task = self.tasks.pop(sid, None)
            if task is not None:
                task.cancel()

    async def answer(self, sid: int, head: dict[str, Any]) -> None:
        self.sim.recorder().count("crew_requests")
        try:
            if head.get("path") == "/events":
                await self.send(
                    {
                        "type": "response",
                        "id": sid,
                        "status": 200,
                        "headers": {"content-type": "text/event-stream"},
                        "streaming": True,
                    }
                )
                interval = self.sim.args.sse_interval
                await asyncio.sleep(self.sim.rng.random() * interval)
                while True:
                    data = f"data: {time.time():.6f}\n\n"
                    await self.send({"type": "response-chunk", "id": sid, "data": data})
                    await asyncio.sleep(interval)
            await self.send(
                {
                    "type": "response",
                    "id": sid,
                    "status": 200,
                    "headers": {"content-type": "application/json"},
                    "body": API_BODY,
                }
            )
        finally:
            self.tasks.pop(sid, None)

    async def push_ws(self, sid: int) -> None:
        interval = self.sim.args.ws_interval
        try:
            await asyncio.sleep(self.sim.rng.random() * interval)
            while True:
                await self.send(
                    {"type": "ws-frame", "id": sid, "data": json.dumps({"push": time.time()})}
                )
                await asyncio.sleep(interval)
        finally:
            self.tasks.pop(sid, None)

    async def close(self) -> None:
        if self.ws is not None and not self.ws.closed:
            await self.ws.close()
        if self.reader is not None:
            await asyncio.gather(self.reader, return_exceptions=True)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--worker", type=int, required=True)
    parser.add_argument("--workers", type=int, required=True)
    parser.add_argument("--ramp", type=float, required=True)
    parser.add_argument("--window-start", type=float, required=True)
    parser.add_argument("--window-end", type=float, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--sse-interval", type=float, default=2.0)
    parser.add_argument("--ws-interval", type=float, default=2.0)
    args = parser.parse_args()
    raise_nofile()
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    crews = manifest["crews"][args.worker :: args.workers]
    runners = manifest["runners"][args.worker :: args.workers]
    rec = Recorder(args.window_start, args.window_end)
    ramp = Recorder(0, args.window_start)
    sim = Sim(args, f"http://127.0.0.1:{args.port}", rec, ramp)
    lag = LoopLag()
    lag_task = asyncio.create_task(lag.run())
    connector = aiohttp.TCPConnector(limit=0, limit_per_host=0, force_close=False)
    async with aiohttp.ClientSession(
        connector=connector,
        cookie_jar=aiohttp.DummyCookieJar(),
        timeout=aiohttp.ClientTimeout(total=60),
    ) as session:
        sim.session = session
        tasks = [
            asyncio.create_task(sim.crew_life(c, args.ramp * i / max(1, len(crews))))
            for i, c in enumerate(crews)
        ]
        tasks += [asyncio.create_task(sim.runner_life(r, 1.0)) for r in runners]
        await asyncio.sleep(max(0.0, args.window_start - time.time()))
        lag.take()
        await asyncio.sleep(max(0.0, args.window_end - time.time()))
        lags = sorted(lag.take())
        sim.stopping.set()
        await asyncio.wait(tasks, timeout=15)
        for task in tasks:
            task.cancel()
    lag_task.cancel()
    write_json(
        Path(args.out),
        {
            "measure": rec.dump(),
            "ramp": ramp.dump(),
            "lag_ms": [round(v * 1000, 2) for v in lags[-2000:]],
            "lag_count": len(lags),
        },
    )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
