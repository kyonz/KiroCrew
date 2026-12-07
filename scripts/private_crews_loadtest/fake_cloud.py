"""A fake Kubernetes API and a fake E2B API on one loopback port, for reconcile load.

Every Crew the manifest places on ``kubernetes`` has a Running, Ready Pod and a
bound claim; every ``e2b`` Crew a running sandbox. Each request waits
``--latency`` seconds first, standing in for the network and the API server, and
is counted per operation so the harness can report what one reconcile pass cost.

Run: ``python fake_cloud.py --manifest <home>/manifest.json --port-file <file>``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
from pathlib import Path
from typing import Any

from aiohttp import web
from common import raise_nofile, write_json

from kiro_crew.private_crews.sandboxes.base import CREW_LABEL, MANAGED_BY, MANAGED_BY_LABEL
from kiro_crew.private_crews.sandboxes.e2b import META_CREW, META_MANAGED_BY

COUNTS = web.AppKey("counts", dict)
STATE = web.AppKey("state", dict)


def _pod(name: str, crew_id: str, ns: str) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": ns,
            "uid": f"uid-{name}",
            "labels": {MANAGED_BY_LABEL: MANAGED_BY, CREW_LABEL: crew_id},
        },
        "status": {
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True"}],
            "containerStatuses": [{"name": "crew", "state": {"running": {}}}],
        },
    }


def _claim(name: str, crew_id: str, ns: str) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {
            "name": f"{name}-data",
            "namespace": ns,
            "uid": f"uid-{name}-data",
            "labels": {MANAGED_BY_LABEL: MANAGED_BY, CREW_LABEL: crew_id},
        },
        "status": {"phase": "Bound"},
    }


def build(manifest: dict[str, Any], latency: float) -> web.Application:
    app = web.Application(client_max_size=4 * 1024 * 1024)
    counts: dict[str, int] = {}
    ns = "kirocrew"
    pods: dict[str, dict[str, Any]] = {}
    claims: dict[str, dict[str, Any]] = {}
    secrets: dict[str, dict[str, Any]] = {}
    sandboxes: dict[str, dict[str, Any]] = {}
    for crew in manifest["crews"]:
        if crew["backend"] == "kubernetes":
            pods[crew["name"]] = _pod(crew["name"], crew["id"], ns)
            claims[crew["name"] + "-data"] = _claim(crew["name"], crew["id"], ns)
        elif crew["backend"] == "e2b":
            sid = "sb" + crew["id"][2:]
            sandboxes[sid] = {
                "sandboxID": sid,
                "state": "running",
                "domain": "e2b.app",
                "metadata": {META_MANAGED_BY: MANAGED_BY, META_CREW: crew["id"]},
            }
    app[COUNTS] = counts
    app[STATE] = {"pods": pods, "claims": claims, "sandboxes": sandboxes}

    def count(op: str) -> None:
        counts[op] = counts.get(op, 0) + 1

    def collection(kind: str) -> dict[str, dict[str, Any]]:
        return {"pods": pods, "persistentvolumeclaims": claims, "secrets": secrets}[kind]

    async def kube_get(request: web.Request) -> web.Response:
        await asyncio.sleep(latency)
        kind, name = request.match_info["kind"], request.match_info["name"]
        count(f"kube.get.{kind}")
        obj = collection(kind).get(name)
        if obj is None:
            return web.json_response({"kind": "Status", "reason": "NotFound"}, status=404)
        return web.json_response(obj)

    async def kube_list(request: web.Request) -> web.Response:
        await asyncio.sleep(latency)
        kind = request.match_info["kind"]
        count(f"kube.list.{kind}")
        selector = request.query.get("labelSelector", "")
        wanted = dict(p.split("=", 1) for p in selector.split(",") if "=" in p)
        items = [
            o
            for o in collection(kind).values()
            if all(o["metadata"].get("labels", {}).get(k) == v for k, v in wanted.items())
        ]
        items.sort(key=lambda o: o["metadata"]["name"])
        start = int(request.query.get("continue") or 0)
        limit = int(request.query.get("limit") or 0) or len(items) or 1
        page = items[start : start + limit]
        meta: dict[str, Any] = {"resourceVersion": "1"}
        if start + limit < len(items):
            meta["continue"] = str(start + limit)
        return web.json_response({"kind": "List", "metadata": meta, "items": page})

    async def kube_post(request: web.Request) -> web.Response:
        await asyncio.sleep(latency)
        kind = request.match_info["kind"]
        count(f"kube.create.{kind}")
        obj = await request.json()
        name = obj["metadata"]["name"]
        obj["metadata"]["uid"] = f"uid-{name}"
        if kind == "pods":
            crew_id = obj["metadata"]["labels"][CREW_LABEL]
            obj = _pod(name, crew_id, ns)
        collection(kind)[name] = obj
        return web.json_response(obj, status=201)

    async def kube_delete(request: web.Request) -> web.Response:
        await asyncio.sleep(latency)
        kind, name = request.match_info["kind"], request.match_info["name"]
        count(f"kube.delete.{kind}")
        obj = collection(kind).pop(name, None)
        if obj is None:
            return web.json_response({"kind": "Status", "reason": "NotFound"}, status=404)
        return web.json_response(obj)

    async def kube_patch(request: web.Request) -> web.Response:
        await asyncio.sleep(latency)
        count("kube.patch")
        return web.json_response({})

    async def e2b_get(request: web.Request) -> web.Response:
        await asyncio.sleep(latency)
        count("e2b.get")
        sandbox = sandboxes.get(request.match_info["sid"])
        if sandbox is None:
            return web.json_response({"message": "not found"}, status=404)
        return web.json_response(sandbox)

    async def e2b_list(request: web.Request) -> web.Response:
        await asyncio.sleep(latency)
        count("e2b.list")
        items = sorted(sandboxes.values(), key=lambda s: s["sandboxID"])
        start = int(request.query.get("nextToken") or 0)
        limit = int(request.query.get("limit") or 0) or len(items) or 1
        page = items[start : start + limit]
        headers = {}
        if start + limit < len(items):
            headers["x-next-token"] = str(start + limit)
        return web.json_response(page, headers=headers)

    async def e2b_timeout(request: web.Request) -> web.Response:
        await asyncio.sleep(latency)
        count("e2b.timeout")
        return web.Response(status=204)

    async def e2b_other(request: web.Request) -> web.Response:
        await asyncio.sleep(latency)
        count(f"e2b.{request.method.lower()}")
        return web.json_response({"message": "not simulated"}, status=501)

    base = "/api/v1/namespaces/{ns}/{kind}"
    app.router.add_get(base, kube_list)
    app.router.add_post(base, kube_post)
    app.router.add_get(base + "/{name}", kube_get)
    app.router.add_delete(base + "/{name}", kube_delete)
    app.router.add_patch(base + "/{name}", kube_patch)
    app.router.add_get("/v2/sandboxes", e2b_list)
    app.router.add_get("/sandboxes/{sid}", e2b_get)
    app.router.add_post("/sandboxes/{sid}/timeout", e2b_timeout)
    app.router.add_route("*", "/sandboxes{tail:.*}", e2b_other)
    return app


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--port-file", required=True)
    parser.add_argument("--counts-file", required=True)
    parser.add_argument("--latency", type=float, default=0.005)
    args = parser.parse_args()
    raise_nofile()
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    app = build(manifest, args.latency)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, backlog=4096)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    Path(args.port_file).write_text(str(port), encoding="utf-8")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    loop.add_signal_handler(signal.SIGINT, stop.set)
    counts_path = Path(args.counts_file)
    while not stop.is_set():
        write_json(counts_path, app[COUNTS])
        try:
            await asyncio.wait_for(stop.wait(), 1.0)
        except asyncio.TimeoutError:
            pass
    write_json(counts_path, app[COUNTS])
    await runner.cleanup()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
