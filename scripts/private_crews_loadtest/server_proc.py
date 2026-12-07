"""The server under test: the real Private Shared Crews app, plus measuring probes.

Builds the server exactly as ``kirocrew private-crews serve`` does
(``build_context`` + ``build_app``, the access log on), listens on loopback port 0
and writes the port to ``--port-file``. Once a second it appends one JSON line to
``--stats-file``: event-loop lag, host connections held, store writes, reconcile
passes and their durations. CPU, RSS and disk writes are read from ``/proc`` by
the driver, outside this process. A watchdog thread samples the event loop's
stack while the loop is stalled past ``STALL_SECONDS`` and appends the stalled
frames, one JSON line per stall, to ``--stalls-file``, so a lag spike names the
code that held the loop.

Run: ``python server_proc.py --home <home> --port-file <file> --stats-file <file>``.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import logging
import os
import signal
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from aiohttp import web
from common import FAKE_E2B_KEY, FAKE_E2B_KEY_ENV, LoopLag, percentile, raise_nofile

from kiro_crew.private_crews import server as server_module
from kiro_crew.private_crews import store as store_module
from kiro_crew.private_crews.config import load_config
from kiro_crew.private_crews.sandboxes import ORCHESTRATOR_KEY
from kiro_crew.private_crews.server import AccessLogger, build_app, build_context

WRITES = {"statements": 0, "transactions": 0}
#: A loop that has not ticked for this long is stalled, and its stack is sampled.
STALL_SECONDS = 0.2
#: How often the loop ticks and the watchdog looks.
TICK_SECONDS = 0.02


class GcTimer:
    """Times every garbage collection, which holds the loop like any other call."""

    def __init__(self) -> None:
        self.started = 0.0
        self.pauses: list[tuple[int, float]] = []

    def __call__(self, phase: str, info: dict[str, Any]) -> None:
        if phase == "start":
            self.started = time.perf_counter()
        else:
            self.pauses.append((int(info["generation"]), time.perf_counter() - self.started))

    def take(self) -> list[tuple[int, float]]:
        taken, self.pauses = self.pauses, []
        return taken


class StallWatchdog:
    """Records where the event loop's thread is while the loop is stalled."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.beat = time.monotonic()
        self.loop_thread = threading.get_ident()
        self.done = threading.Event()

    async def tick(self) -> None:
        while True:
            self.beat = time.monotonic()
            await asyncio.sleep(TICK_SECONDS)

    def watch(self) -> None:
        with self.path.open("a", encoding="utf-8") as out:
            while not self.done.wait(TICK_SECONDS):
                stalled = time.monotonic() - self.beat
                if stalled < STALL_SECONDS:
                    continue
                frame = sys._current_frames().get(self.loop_thread)
                if frame is None:
                    continue
                stack = [
                    f"{f.filename.rsplit('site-packages/', 1)[-1]}:{f.lineno} {f.name}"
                    for f in traceback.extract_stack(frame)
                ]
                record = {"at": time.time(), "stalled_s": round(stalled, 3), "stack": stack}
                out.write(json.dumps(record) + "\n")
                out.flush()


def _count_store_writes() -> None:
    """Count write statements and transactions, whatever the store's version does."""
    store_cls = store_module.Store
    original_run = store_cls._run

    def counted_run(self: Any, sql: str, args: tuple = ()) -> int:
        WRITES["statements"] += 1
        WRITES["transactions"] += 1
        return original_run(self, sql, args)

    store_cls._run = counted_run  # type: ignore[method-assign]
    tx_cls = store_module._Transaction
    original_enter = tx_cls.__enter__

    def counted_enter(self: Any) -> Any:
        WRITES["transactions"] += 1
        return original_enter(self)

    tx_cls.__enter__ = counted_enter  # type: ignore[method-assign]


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", required=True)
    parser.add_argument("--port-file", required=True)
    parser.add_argument("--stats-file", required=True)
    parser.add_argument("--log-file", required=True)
    parser.add_argument("--stalls-file", required=True)
    args = parser.parse_args()
    raise_nofile()
    os.environ[FAKE_E2B_KEY_ENV] = FAKE_E2B_KEY
    logging.basicConfig(
        filename=args.log_file,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    _count_store_writes()
    home = Path(args.home)
    ctx = build_context(load_config(home))
    app = build_app(ctx)
    orchestrator = app[ORCHESTRATOR_KEY]
    tune_gc = getattr(server_module, "tune_gc", None)
    if callable(tune_gc):
        tune_gc()
    passes: list[float] = []
    original_pass = orchestrator.reconcile_once

    async def timed_pass() -> None:
        start = time.perf_counter()
        try:
            await original_pass()
        finally:
            passes.append(time.perf_counter() - start)

    orchestrator.reconcile_once = timed_pass  # type: ignore[method-assign]
    runner = web.AppRunner(app, access_log_class=AccessLogger, handle_signals=False)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, backlog=8192)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    Path(args.port_file).write_text(str(port), encoding="utf-8")
    lag = LoopLag()
    lag_task = asyncio.create_task(lag.run())
    watchdog = StallWatchdog(Path(args.stalls_file))
    tick_task = asyncio.create_task(watchdog.tick())
    watcher = threading.Thread(target=watchdog.watch, name="stall-watchdog", daemon=True)
    watcher.start()
    gc_timer = GcTimer()
    gc.callbacks.append(gc_timer)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    loop.add_signal_handler(signal.SIGINT, stop.set)
    stats_path = Path(args.stats_file)
    with stats_path.open("a", encoding="utf-8") as out:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), 1.0)
            except asyncio.TimeoutError:
                pass
            values = sorted(lag.take())
            hub: Any = ctx.hub
            pauses = gc_timer.take()
            line = {
                "at": time.time(),
                "lag_max_ms": round((values[-1] if values else 0.0) * 1000, 2),
                "lag_p99_ms": round(percentile(values, 0.99) * 1000, 2),
                "lag_p50_ms": round(percentile(values, 0.50) * 1000, 2),
                "connections": len(getattr(hub, "_connections", {})),
                "db_statements": WRITES["statements"],
                "db_transactions": WRITES["transactions"],
                "db_rows_changed": _rows_changed(ctx.store),
                "passes": list(passes),
                "gc_pause_max_ms": round(max((p for _, p in pauses), default=0.0) * 1000, 2),
                "gc_full_collections": sum(1 for g, _ in pauses if g == 2),
            }
            passes.clear()
            out.write(json.dumps(line) + "\n")
            out.flush()
    lag_task.cancel()
    tick_task.cancel()
    watchdog.done.set()
    watcher.join()
    await runner.cleanup()


def _rows_changed(store: Any) -> int:
    counter = getattr(store, "rows_changed", None)
    if callable(counter):
        return int(counter())
    db = getattr(store, "_db", None)
    return int(db.total_changes) if db is not None else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
