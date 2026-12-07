"""What every process of the Private Shared Crews load harness shares.

The harness is a measurement tool, not a test: it runs outside pytest, on
loopback only, and writes what it measured as JSON. See ``run.py``.
"""

from __future__ import annotations

import json
import math
import os
import resource
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

#: The server's public URL. ``https`` so access tokens are minted and signed per
#: viewer, as in a deployment; the harness speaks plain HTTP to the loopback port
#: and names the host in ``Host``, as a TLS-terminating proxy in front would.
PUBLIC_URL = "https://crews.loadtest.example"
PUBLIC_HOST = "crews.loadtest.example"
CREW_DOMAIN = PUBLIC_HOST
PASSWORD = "load-test-password-0123456789"
SESSION_COOKIE = "__Host-pcs_session"
VIEWER_COOKIE = "__Host-pcs_crew"
CSRF_HEADER = "X-PCS-CSRF"
FAKE_E2B_KEY_ENV = "PC_LOADTEST_E2B_KEY"
FAKE_E2B_KEY = "e2b_loadtest_key"


def raise_nofile(wanted: int = 1_048_576) -> int:
    """Raise this process's open-file limit as far as the hard limit allows.

    Each simulated Crew holds a socket, and each viewer stream one more, on both
    sides of loopback, so the default soft limit (often 1024) is far too low.
    """
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = min(wanted, hard) if hard != resource.RLIM_INFINITY else wanted
    if soft < target:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
        except (ValueError, OSError):
            return soft
        return target
    return soft


def percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    index = min(len(sorted_values) - 1, max(0, math.ceil(fraction * len(sorted_values)) - 1))
    return sorted_values[index]


@dataclass
class Recorder:
    """Latencies and errors per operation, counted only inside the measuring window."""

    window_start: float
    window_end: float
    samples: dict[str, list[float]] = field(default_factory=dict)
    errors: dict[str, int] = field(default_factory=dict)
    error_kinds: dict[str, dict[str, int]] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    def in_window(self, at: Optional[float] = None) -> bool:
        now = time.time() if at is None else at
        return self.window_start <= now < self.window_end

    def ok(self, op: str, seconds: float) -> None:
        if self.in_window():
            self.samples.setdefault(op, []).append(seconds)

    def count(self, op: str, n: int = 1) -> None:
        if self.in_window():
            self.counts[op] = self.counts.get(op, 0) + n

    def error(self, op: str, kind: str) -> None:
        if self.in_window():
            self.errors[op] = self.errors.get(op, 0) + 1
            kinds = self.error_kinds.setdefault(op, {})
            kinds[kind[:80]] = kinds.get(kind[:80], 0) + 1

    def dump(self) -> dict[str, Any]:
        return {
            "samples": self.samples,
            "errors": self.errors,
            "error_kinds": self.error_kinds,
            "counts": self.counts,
        }


def merge_dumps(dumps: list[dict[str, Any]], seconds: float) -> dict[str, Any]:
    """Every worker's recorder merged into one summary per operation."""
    samples: dict[str, list[float]] = {}
    errors: dict[str, int] = {}
    kinds: dict[str, dict[str, int]] = {}
    counts: dict[str, int] = {}
    for dump in dumps:
        for op, values in dump["samples"].items():
            samples.setdefault(op, []).extend(values)
        for op, n in dump["errors"].items():
            errors[op] = errors.get(op, 0) + n
        for op, table in dump["error_kinds"].items():
            into = kinds.setdefault(op, {})
            for kind, n in table.items():
                into[kind] = into.get(kind, 0) + n
        for op, n in dump["counts"].items():
            counts[op] = counts.get(op, 0) + n
    summary: dict[str, Any] = {}
    for op in sorted(set(samples) | set(errors)):
        values = sorted(samples.get(op, []))
        failed = errors.get(op, 0)
        total = len(values) + failed
        summary[op] = {
            "count": len(values),
            "errors": failed,
            "error_rate": round(failed / total, 5) if total else 0.0,
            "per_second": round(total / seconds, 2) if seconds else 0.0,
            "p50_ms": round(percentile(values, 0.50) * 1000, 2),
            "p95_ms": round(percentile(values, 0.95) * 1000, 2),
            "p99_ms": round(percentile(values, 0.99) * 1000, 2),
            "max_ms": round((values[-1] if values else 0.0) * 1000, 2),
        }
        if op in kinds:
            summary[op]["error_kinds"] = kinds[op]
    return {"ops": summary, "counts": {k: counts[k] for k in sorted(counts)}}


class LoopLag:
    """How late the event loop wakes a 50 ms timer: the lag every coroutine sees."""

    def __init__(self, interval: float = 0.05) -> None:
        self.interval = interval
        self.values: list[float] = []

    async def run(self) -> None:
        import asyncio

        loop = asyncio.get_running_loop()
        while True:
            start = loop.time()
            await asyncio.sleep(self.interval)
            self.values.append(max(0.0, loop.time() - start - self.interval))

    def take(self) -> list[float]:
        values, self.values = self.values, []
        return values


_CLK_TCK = os.sysconf("SC_CLK_TCK")
_PAGE = os.sysconf("SC_PAGE_SIZE")


@dataclass
class ProcSample:
    at: float
    cpu_seconds: float
    rss_bytes: int
    write_bytes: int
    fds: int
    threads: int


def sample_process(pid: int) -> Optional[ProcSample]:
    """CPU seconds, RSS, bytes written to disk, open files and threads of ``pid``."""
    base = Path(f"/proc/{pid}")
    try:
        stat = (base / "stat").read_text().rsplit(")", 1)[1].split()
        statm = (base / "statm").read_text().split()
        io = dict(
            line.split(": ") for line in (base / "io").read_text().splitlines() if ": " in line
        )
        fds = len(os.listdir(base / "fd"))
    except (OSError, IndexError, ValueError):
        return None
    return ProcSample(
        at=time.time(),
        cpu_seconds=(int(stat[11]) + int(stat[12])) / _CLK_TCK,
        rss_bytes=int(statm[1]) * _PAGE,
        write_bytes=int(io.get("write_bytes", 0)),
        fds=fds,
        threads=int(stat[17]),
    )


def write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
