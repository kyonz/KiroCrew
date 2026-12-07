#!/usr/bin/env python3
"""Load-test the Private Shared Crews server: N Crews, M members, A active people.

One run, on loopback only:

1. seeds a fresh server home (``seed.py``): ``--members`` local accounts each
   signed in once, ``--crews`` Crews (80 % personal, 20 % team Crews shared with
   ten people each) spread over the three sandbox backends, the runners that hold
   the ``runner`` third, and API tokens for machine viewers;
2. starts the fake Kubernetes and E2B APIs (``fake_cloud.py``) and the real server
   (``server_proc.py``) in their own processes;
3. starts ``--host-workers`` processes of simulated Crews (``sim_hosts.py``), which
   ramp their lease renewals and host connections up over ``--ramp`` seconds, and
   ``--people-workers`` processes of simulated people (``sim_people.py``);
4. measures for ``--measure`` seconds after ``--settle`` more, then stops
   everything and writes one JSON result (``--out``).

The server's CPU, RSS, disk writes and open files come from ``/proc``; its event
loop lag, store writes, reconcile passes and collector pauses from its own
probes, and ``detail.loop_stalls`` names the code the loop was in whenever it
stalled for 200 ms or more.

Usage::

    PYTHONPATH=src python scripts/private_crews_loadtest/run.py \\
        --crews 3000 --members 5000 --active 3000 --out results.json

Each process raises its own open-file limit to the hard limit; 3000 Crews with
3000 active people hold about 18,000 sockets across the processes, so the hard
limit (``ulimit -Hn``) must be at least 20,000.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import merge_dumps, percentile, sample_process, write_json  # noqa: E402
from seed import seed, server_config  # noqa: E402

HERE = Path(__file__).resolve().parent


def _wait_file(path: Path, proc: subprocess.Popen, seconds: float = 120) -> str:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if path.exists() and path.read_text().strip():
            return path.read_text().strip()
        if proc.poll() is not None:
            raise RuntimeError(f"{proc.args!r} exited with {proc.returncode}")
        time.sleep(0.2)
    raise RuntimeError(f"{path} did not appear")


def _spawn(script: str, *args: str, log: Path) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, str(HERE / script), *args],
        stdout=log.open("w"),
        stderr=subprocess.STDOUT,
        env=os.environ.copy(),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--crews", type=int, default=3000)
    parser.add_argument("--members", type=int, default=5000)
    parser.add_argument("--active", type=int, default=3000)
    parser.add_argument("--ramp", type=float, default=60.0)
    parser.add_argument("--settle", type=float, default=30.0)
    parser.add_argument("--measure", type=float, default=90.0)
    parser.add_argument("--host-workers", type=int, default=2)
    parser.add_argument("--people-workers", type=int, default=2)
    parser.add_argument("--cloud-latency", type=float, default=0.005)
    parser.add_argument("--label", default="")
    parser.add_argument("--out", required=True)
    parser.add_argument("--keep", action="store_true", help="keep the server home")
    parser.add_argument("people_args", nargs="*", help="passed to sim_people.py after --")
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="pc-load-"))
    home = work / "home"
    print(f"seeding {args.members} members and {args.crews} Crews in {home}", flush=True)
    started = time.time()
    manifest = seed(home, members=args.members, crews=args.crews, cloud_url="http://127.0.0.1:1")
    seed_seconds = time.time() - started
    procs: list[subprocess.Popen] = []
    try:
        cloud = _spawn(
            "fake_cloud.py",
            "--manifest",
            str(home / "manifest.json"),
            "--port-file",
            str(work / "cloud.port"),
            "--counts-file",
            str(work / "cloud.json"),
            "--latency",
            str(args.cloud_latency),
            log=work / "cloud.log",
        )
        procs.append(cloud)
        cloud_url = f"http://127.0.0.1:{_wait_file(work / 'cloud.port', cloud)}"
        (home / "server.json").write_text(json.dumps(server_config(cloud_url)), encoding="utf-8")
        server = _spawn(
            "server_proc.py",
            "--home",
            str(home),
            "--port-file",
            str(work / "server.port"),
            "--stats-file",
            str(work / "server-stats.jsonl"),
            "--log-file",
            str(work / "server-access.log"),
            "--stalls-file",
            str(work / "server-stalls.jsonl"),
            log=work / "server.log",
        )
        procs.append(server)
        port = _wait_file(work / "server.port", server)
        begin = time.time() + 3
        window_start = begin + args.ramp + args.settle
        window_end = window_start + args.measure
        common = [
            "--manifest",
            str(home / "manifest.json"),
            "--port",
            port,
            "--ramp",
            str(args.ramp),
            "--window-start",
            str(window_start),
            "--window-end",
            str(window_end),
        ]
        workers: list[subprocess.Popen] = []
        for i in range(args.host_workers):
            workers.append(
                _spawn(
                    "sim_hosts.py",
                    *common,
                    "--worker",
                    str(i),
                    "--workers",
                    str(args.host_workers),
                    "--out",
                    str(work / f"hosts-{i}.json"),
                    log=work / f"hosts-{i}.log",
                )
            )
        for i in range(args.people_workers):
            workers.append(
                _spawn(
                    "sim_people.py",
                    *common,
                    "--worker",
                    str(i),
                    "--workers",
                    str(args.people_workers),
                    "--active",
                    str(args.active),
                    "--out",
                    str(work / f"people-{i}.json"),
                    *args.people_args,
                    log=work / f"people-{i}.log",
                )
            )
        procs.extend(workers)
        samples: list[tuple[str, Any]] = []
        clouds: dict[str, dict[str, int]] = {}
        while any(w.poll() is None for w in workers):
            now = time.time()
            for mark, at in (("start", window_start), ("end", window_end)):
                if mark not in clouds and now >= at:
                    clouds[mark] = json.loads((work / "cloud.json").read_text())
            if window_start <= now <= window_end:
                samples.append(("server", sample_process(server.pid)))
                for w in workers:
                    samples.append((f"worker-{w.pid}", sample_process(w.pid)))
            if now > window_end + 120:
                raise RuntimeError("the workers did not finish")
            time.sleep(1.0)
            if server.poll() is not None:
                raise RuntimeError("the server exited")
        result = _report(
            args, work, samples, clouds, window_start, window_end, manifest, seed_seconds
        )
        write_json(Path(args.out), result)
        print(json.dumps(result["summary"], indent=2), flush=True)
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
        for proc in procs:
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print(f"kept {work}")
    return 0


def _stalls(path: Path, window_start: float, window_end: float) -> list[dict[str, Any]]:
    """Where the loop was while stalled in the window: the deepest server frame, by samples."""
    if not path.exists():
        return []
    sites: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if not window_start <= record["at"] <= window_end:
            continue
        ours = [f for f in record["stack"] if "kiro_crew/" in f]
        site = (ours or record["stack"] or ["?"])[-1]
        entry = sites.setdefault(site, {"site": site, "samples": 0, "longest_s": 0.0})
        entry["samples"] += 1
        entry["longest_s"] = max(entry["longest_s"], record["stalled_s"])
    return sorted(sites.values(), key=lambda e: -e["samples"])[:10]


def _rate(series: list[Any], key: str) -> float:
    if len(series) < 2:
        return 0.0
    first, last = series[0], series[-1]
    return (getattr(last, key) - getattr(first, key)) / max(1e-9, last.at - first.at)


def _report(
    args: argparse.Namespace,
    work: Path,
    samples: list[tuple[str, Any]],
    clouds: dict[str, dict[str, int]],
    window_start: float,
    window_end: float,
    manifest: dict[str, Any],
    seed_seconds: float,
) -> dict[str, Any]:
    seconds = window_end - window_start
    dumps, ramp_dumps, lags = [], [], []
    for path in sorted(work.glob("hosts-*.json")) + sorted(work.glob("people-*.json")):
        data = json.loads(path.read_text())
        dumps.append(data["measure"])
        if "ramp" in data:
            ramp_dumps.append(data["ramp"])
        lags.append({"worker": path.stem, "p99_ms": percentile(data["lag_ms"], 0.99)})
    merged = merge_dumps(dumps, seconds)
    ramp = merge_dumps(ramp_dumps, args.ramp + args.settle) if ramp_dumps else {}
    server_series = [s for name, s in samples if name == "server" and s is not None]
    workers: dict[str, list[Any]] = {}
    for name, sample in samples:
        if name != "server" and sample is not None:
            workers.setdefault(name, []).append(sample)
    stats = [
        json.loads(line)
        for line in (work / "server-stats.jsonl").read_text().splitlines()
        if line.strip()
    ]
    inside = [s for s in stats if window_start <= s["at"] <= window_end]
    passes = [p for s in stats if window_start - 60 <= s["at"] <= window_end for p in s["passes"]]

    def per_second(key: str) -> float:
        if len(inside) < 2:
            return 0.0
        return (inside[-1][key] - inside[0][key]) / (inside[-1]["at"] - inside[0]["at"])

    start_counts, end_counts = clouds.get("start", {}), clouds.get("end", {})
    cloud = {
        op: round((end_counts[op] - start_counts.get(op, 0)) / seconds, 2) for op in end_counts
    }
    server = {
        "cpu_percent": round(100 * _rate(server_series, "cpu_seconds"), 1),
        "rss_mb_max": round(max((s.rss_bytes for s in server_series), default=0) / 2**20, 1),
        "disk_write_kb_per_s": round(_rate(server_series, "write_bytes") / 1024, 1),
        "open_files_max": max((s.fds for s in server_series), default=0),
        "threads_max": max((s.threads for s in server_series), default=0),
        "loop_lag_p50_ms": round(statistics.median([s["lag_p50_ms"] for s in inside] or [0]), 2),
        "loop_lag_p99_ms": round(statistics.median([s["lag_p99_ms"] for s in inside] or [0]), 2),
        "loop_lag_max_ms": max((s["lag_max_ms"] for s in inside), default=0),
        "host_connections": inside[-1]["connections"] if inside else 0,
        "gc_pause_max_ms": max((s.get("gc_pause_max_ms", 0) for s in inside), default=0),
        "gc_full_collections": sum(s.get("gc_full_collections", 0) for s in inside),
        "db_write_statements_per_s": round(per_second("db_statements"), 1),
        "db_write_transactions_per_s": round(per_second("db_transactions"), 1),
        "db_rows_changed_per_s": round(per_second("db_rows_changed"), 1),
        "reconcile_passes": len(passes),
        "reconcile_pass_s_median": round(statistics.median(passes), 2) if passes else None,
        "reconcile_pass_s_max": round(max(passes), 2) if passes else None,
    }
    load_cpu = {
        name: round(100 * _rate(series, "cpu_seconds"), 1) for name, series in workers.items()
    }
    summary = {
        "label": args.label,
        "crews": args.crews,
        "members": args.members,
        "active_people": args.active,
        "server": server,
        "ops": {
            op: {k: v for k, v in o.items() if k != "error_kinds"}
            for op, o in merged["ops"].items()
        },
        "load_generator_cpu_percent": load_cpu,
        "load_generator_loop_lag_p99_ms": lags,
    }
    return {
        "summary": summary,
        "detail": {
            "ops": merged,
            "ramp": ramp,
            "cloud_requests_per_s": cloud,
            "seed_seconds": round(seed_seconds, 1),
            "loop_stalls": _stalls(work / "server-stalls.jsonl", window_start, window_end),
            "runners": len(manifest["runners"]),
            "settings": vars(args),
            "measure_seconds": seconds,
        },
    }


if __name__ == "__main__":
    sys.exit(main())
