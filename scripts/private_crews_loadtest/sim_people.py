"""Simulated people: portal polling, sign-ins, opening Crews, and relayed viewer traffic.

Each active person opens one Crew (their own personal Crew, else a team Crew
shared with them) through the portal's ``open`` and the ticket redeem, then holds
what a Crew dashboard tab holds:

* one server-sent event stream (``GET /events``), each event's delivery lag measured;
* one WebSocket, the Crew's pushes' lag and the round trip of their own messages
  (sent every ``--ws-send-interval`` s) measured;
* a relayed ``GET /api/...`` every ``--http-interval`` s (exponential gaps);
* the portal's Crew list, ``GET /api/v1/crews``, every ``--poll-interval`` s.

Beside them, across all people: password sign-ins (``--signin-rate`` per second,
each one scrypt), fresh ``open``s (``--open-rate``), and machine viewers
(``--machine-rate``: ``ListCrewEndpoints``, ``CreateCrewAccessToken``, then a
relayed request with ``Kiro-Relay-Authorization``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import aiohttp
from common import (
    CREW_DOMAIN,
    CSRF_HEADER,
    PASSWORD,
    PUBLIC_HOST,
    PUBLIC_URL,
    SESSION_COOKIE,
    VIEWER_COOKIE,
    LoopLag,
    Recorder,
    raise_nofile,
)
from common import write_json as write_result

from kiro_crew.private_crews.lease_service import LIST_TARGET, MINT_TARGET
from kiro_crew.relay_client.lease import AWS_JSON_CONTENT_TYPE


def _cookie(response: aiohttp.ClientResponse, name: str) -> str:
    for value in response.headers.getall("Set-Cookie", []):
        pair = value.split(";", 1)[0]
        key, _, val = pair.partition("=")
        if key.strip() == name:
            return val.strip()
    return ""


class People:
    def __init__(self, args: argparse.Namespace, manifest: dict[str, Any], rec: Recorder):
        self.args = args
        self.base = f"http://127.0.0.1:{args.port}"
        self.rec = rec
        self.rng = random.Random(args.worker)
        self.session: Optional[aiohttp.ClientSession] = None
        self.stopping = asyncio.Event()
        self.members = manifest["members"]
        self.crew_of: dict[str, dict[str, Any]] = {}
        for crew in manifest["crews"]:
            if crew["kind"] == "personal":
                self.crew_of.setdefault(crew["owner"], crew)
        for crew in manifest["crews"]:
            if crew["kind"] == "team":
                for mate in crew["shared"]:
                    self.crew_of.setdefault(mate, crew)
        self.tokens: dict[str, str] = manifest["api_tokens"]

    # -- helpers -----------------------------------------------------------------------
    def public(self, member: dict[str, Any], **more: str) -> dict[str, str]:
        return {
            "Host": PUBLIC_HOST,
            "Origin": PUBLIC_URL,
            "Accept": "application/json",
            "Cookie": f"{SESSION_COOKIE}={member['session']}",
            CSRF_HEADER: member["csrf"],
            **more,
        }

    @staticmethod
    def crew_host(crew: dict[str, Any]) -> str:
        return f"{crew['endpoint']}.{CREW_DOMAIN}"

    async def timed(self, op: str, coro: Any) -> Any:
        start = time.perf_counter()
        try:
            result = await coro
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            self.rec.error(op, type(exc).__name__)
            return None
        if isinstance(result, tuple) and result and result[0] == "error":
            self.rec.error(op, result[1])
            return None
        self.rec.ok(op, time.perf_counter() - start)
        return result

    async def pause(self, mean: float) -> bool:
        """Wait an exponential gap with this mean; ``False`` once the run is ending."""
        try:
            await asyncio.wait_for(self.stopping.wait(), self.rng.expovariate(1.0 / mean))
        except asyncio.TimeoutError:
            return True
        return False

    # -- portal --------------------------------------------------------------------------
    async def _open(self, member: dict[str, Any], crew: dict[str, Any]) -> Any:
        assert self.session is not None
        async with self.session.post(
            f"{self.base}/api/v1/crews/{crew['id']}/open",
            data="{}",
            headers=self.public(member, **{"Content-Type": "application/json"}),
        ) as resp:
            if resp.status != 200:
                return ("error", f"open http {resp.status}")
            url = (await resp.json())["url"]
        parts = urlsplit(url)
        async with self.session.get(
            f"{self.base}{parts.path}?{parts.query}",
            headers={"Host": parts.netloc},
            allow_redirects=False,
        ) as resp:
            if resp.status != 303:
                return ("error", f"redeem http {resp.status}")
            return _cookie(resp, VIEWER_COOKIE)

    async def open_crew(self, member: dict[str, Any], crew: dict[str, Any]) -> str:
        return await self.timed("open", self._open(member, crew)) or ""

    async def _list(self, member: dict[str, Any]) -> Any:
        assert self.session is not None
        async with self.session.get(
            f"{self.base}/api/v1/crews", headers=self.public(member)
        ) as resp:
            body = await resp.read()
            return ("error", f"http {resp.status}") if resp.status != 200 else body

    async def _sign_in(self, member: dict[str, Any]) -> Any:
        assert self.session is not None
        async with self.session.post(
            f"{self.base}/auth/password",
            data={"username": member["username"], "password": PASSWORD},
            headers={"Host": PUBLIC_HOST, "Origin": PUBLIC_URL, "Accept": "application/json"},
        ) as resp:
            await resp.read()
            if resp.status != 200 or not _cookie(resp, SESSION_COOKIE):
                return ("error", f"http {resp.status}")
            return True

    # -- the viewer -------------------------------------------------------------------
    async def _get(self, crew: dict[str, Any], cookie: str, path: str) -> Any:
        assert self.session is not None
        async with self.session.get(
            self.base + path,
            headers={"Host": self.crew_host(crew), "Cookie": f"{VIEWER_COOKIE}={cookie}"},
        ) as resp:
            body = await resp.read()
            return ("error", f"http {resp.status}") if resp.status != 200 else body

    async def sse(self, crew: dict[str, Any], cookie: str) -> None:
        assert self.session is not None
        while not self.stopping.is_set():
            start = time.perf_counter()
            try:
                async with self.session.get(
                    self.base + "/events",
                    headers={
                        "Host": self.crew_host(crew),
                        "Cookie": f"{VIEWER_COOKIE}={cookie}",
                        "Accept": "text/event-stream",
                    },
                    timeout=aiohttp.ClientTimeout(total=None, sock_read=None),
                ) as resp:
                    if resp.status != 200:
                        self.rec.error("sse_open", f"http {resp.status}")
                        await self.pause(5)
                        continue
                    self.rec.ok("sse_open", time.perf_counter() - start)
                    async for line in resp.content:
                        if line.startswith(b"data: "):
                            self.rec.ok("sse_event_lag", time.time() - float(line[6:]))
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                if not self.stopping.is_set():
                    self.rec.error("sse_stream", type(exc).__name__)
            if not self.stopping.is_set():
                self.rec.error("sse_stream", "ended")
                await self.pause(2)

    async def websocket(self, crew: dict[str, Any], cookie: str) -> None:
        assert self.session is not None
        host = self.crew_host(crew)
        while not self.stopping.is_set():
            start = time.perf_counter()
            try:
                ws = await self.session.ws_connect(
                    self.base.replace("http", "ws") + "/ws",
                    headers={
                        "Host": host,
                        "Cookie": f"{VIEWER_COOKIE}={cookie}",
                        "Origin": f"https://{host}",
                    },
                    autoping=True,
                )
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                self.rec.error("ws_open", type(exc).__name__)
                await self.pause(5)
                continue
            self.rec.ok("ws_open", time.perf_counter() - start)
            sender = asyncio.create_task(self._ws_send(ws))
            try:
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    data = json.loads(msg.data)
                    if "push" in data:
                        self.rec.ok("ws_push_lag", time.time() - data["push"])
                    elif "echo" in data:
                        self.rec.ok("ws_rtt", time.time() - data["echo"])
            finally:
                sender.cancel()
            if not self.stopping.is_set():
                self.rec.error("ws_stream", f"closed {ws.close_code}")
                await self.pause(2)
        return None

    async def _ws_send(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        while await self.pause(self.args.ws_send_interval):
            await ws.send_str(json.dumps({"echo": time.time(), "pad": "y" * 128}))

    async def person(self, member: dict[str, Any], crew: dict[str, Any], delay: float) -> None:
        await asyncio.sleep(delay)
        cookie = await self.open_crew(member, crew)
        if not cookie:
            return
        streams = [
            asyncio.create_task(self.sse(crew, cookie)),
            asyncio.create_task(self.websocket(crew, cookie)),
            asyncio.create_task(self._poll(member)),
        ]
        while await self.pause(self.args.http_interval):
            await self.timed("http_relay", self._get(crew, cookie, "/api/state"))
        for task in streams:
            task.cancel()
        await asyncio.gather(*streams, return_exceptions=True)

    async def _poll(self, member: dict[str, Any]) -> None:
        await asyncio.sleep(self.rng.random() * self.args.poll_interval)
        while True:
            await self.timed("crew_list", self._list(member))
            await asyncio.sleep(self.args.poll_interval)

    # -- the rest of the population -----------------------------------------------------
    async def at_rate(self, rate: float, action: Any) -> None:
        if rate <= 0:
            return
        while await self.pause(1.0 / rate):
            asyncio.ensure_future(action())

    async def sign_in_one(self) -> None:
        await self.timed("sign_in", self._sign_in(self.rng.choice(self.members)))

    async def open_one(self) -> None:
        member = self.rng.choice(self.members)
        crew = self.crew_of.get(member["id"])
        if crew is not None:
            await self.open_crew(member, crew)

    async def machine_one(self) -> None:
        member_id = self.rng.choice(list(self.tokens))
        await self.timed("machine_viewer", self._machine(self.tokens[member_id]))

    async def _cps(self, token: str, target: str, body: dict[str, Any]) -> Any:
        assert self.session is not None
        async with self.session.post(
            self.base + "/cps",
            data=json.dumps(body),
            headers={
                "Content-Type": AWS_JSON_CONTENT_TYPE,
                "X-Amz-Target": target,
                "Authorization": f"Bearer {token}",
                "Host": PUBLIC_HOST,
            },
        ) as resp:
            return resp.status, await resp.json(content_type=None)

    async def _machine(self, token: str) -> Any:
        assert self.session is not None
        status, listed = await self._cps(token, LIST_TARGET, {})
        if status != 200:
            return ("error", f"list http {status}")
        connected = [
            e for e in listed["crewEndpoints"] if e["relayConnectionStatus"] == "CONNECTED"
        ]
        if not connected:
            return True
        endpoint = self.rng.choice(connected)["endpointId"]
        status, minted = await self._cps(token, MINT_TARGET, {"endpointId": endpoint})
        if status != 200:
            return ("error", f"mint http {status}")
        async with self.session.get(
            self.base + "/api/machine",
            headers={
                "Host": f"{endpoint}.{CREW_DOMAIN}",
                "Kiro-Relay-Authorization": f"Bearer {minted['accessToken']}",
            },
        ) as resp:
            await resp.read()
            return ("error", f"relay http {resp.status}") if resp.status != 200 else True


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--worker", type=int, required=True)
    parser.add_argument("--workers", type=int, required=True)
    parser.add_argument("--active", type=int, required=True)
    parser.add_argument("--ramp", type=float, required=True)
    parser.add_argument("--window-start", type=float, required=True)
    parser.add_argument("--window-end", type=float, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--http-interval", type=float, default=10.0)
    parser.add_argument("--poll-interval", type=float, default=15.0)
    parser.add_argument("--ws-send-interval", type=float, default=10.0)
    parser.add_argument("--signin-rate", type=float, default=2.0)
    parser.add_argument("--open-rate", type=float, default=5.0)
    parser.add_argument("--machine-rate", type=float, default=2.0)
    args = parser.parse_args()
    raise_nofile()
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    rec = Recorder(args.window_start, args.window_end)
    people = People(args, manifest, rec)
    active = [m for m in manifest["members"] if m["id"] in people.crew_of][: args.active]
    mine = active[args.worker :: args.workers]
    lag = LoopLag()
    lag_task = asyncio.create_task(lag.run())
    connector = aiohttp.TCPConnector(limit=0, limit_per_host=0)
    async with aiohttp.ClientSession(
        connector=connector,
        cookie_jar=aiohttp.DummyCookieJar(),
        timeout=aiohttp.ClientTimeout(total=60),
    ) as session:
        people.session = session
        share = 1.0 / args.workers
        tasks = [
            asyncio.create_task(
                people.person(m, people.crew_of[m["id"]], args.ramp * (0.5 + i / max(1, len(mine))))
            )
            for i, m in enumerate(mine)
        ]
        await asyncio.sleep(max(0.0, args.window_start - time.time() - 5))
        tasks += [
            asyncio.create_task(people.at_rate(args.signin_rate * share, people.sign_in_one)),
            asyncio.create_task(people.at_rate(args.open_rate * share, people.open_one)),
            asyncio.create_task(people.at_rate(args.machine_rate * share, people.machine_one)),
        ]
        await asyncio.sleep(max(0.0, args.window_start - time.time()))
        lag.take()
        await asyncio.sleep(max(0.0, args.window_end - time.time()))
        lags = sorted(lag.take())
        people.stopping.set()
        await asyncio.wait(tasks, timeout=15)
        for task in tasks:
            task.cancel()
    lag_task.cancel()
    write_result(
        Path(args.out),
        {
            "measure": rec.dump(),
            "lag_ms": [round(v * 1000, 2) for v in lags[-2000:]],
            "lag_count": len(lags),
            "active": len(mine),
        },
    )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
