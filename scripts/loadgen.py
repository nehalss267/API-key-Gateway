from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

import httpx


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[index]


def load_keys(path: Path) -> list[str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    keys = [item["key"] for item in raw if "key" in item]
    if not keys:
        raise SystemExit(f"No usable credentials found in {path}. Run scripts.seed first.")
    return keys


async def run(args: argparse.Namespace) -> int:
    keys = load_keys(Path(args.keys))
    urls = [url.strip().rstrip("/") for url in args.url.split(",") if url.strip()]
    if not urls:
        raise SystemExit("--url must contain at least one base URL")
    latencies: list[float] = []
    limiter_latencies: list[float] = []
    statuses: dict[int, int] = {}
    end_at = time.perf_counter() + args.duration
    interval = args.workers / args.rps
    lock = asyncio.Lock()

    async with httpx.AsyncClient(timeout=30.0) as client:

        async def worker(worker_id: int) -> None:
            next_at = time.perf_counter()
            index = worker_id
            base_url = urls[worker_id % len(urls)]
            while time.perf_counter() < end_at:
                key = keys[index % len(keys)]
                started = time.perf_counter()
                limiter_ms: float | None = None
                try:
                    response = await client.get(
                        f"{base_url}{args.path}",
                        headers={"Authorization": f"Bearer {key}"},
                    )
                    status = response.status_code
                    server_timing = response.headers.get("server-timing", "")
                    for part in server_timing.split(","):
                        name, _, value = part.strip().partition(";")
                        if name == "limiter" and value.startswith("dur="):
                            limiter_ms = float(value.removeprefix("dur="))
                except httpx.HTTPError:
                    status = 0
                elapsed_ms = (time.perf_counter() - started) * 1000
                async with lock:
                    latencies.append(elapsed_ms)
                    if limiter_ms is not None:
                        limiter_latencies.append(limiter_ms)
                    statuses[status] = statuses.get(status, 0) + 1
                index += args.workers
                next_at += interval
                sleep_for = next_at - time.perf_counter()
                if sleep_for > 0:
                    await asyncio.sleep(sleep_for)

        await asyncio.gather(*(worker(i) for i in range(args.workers)))

    total = len(latencies)
    if total == 0:
        print("No requests completed.")
        return 1
    success = statuses.get(200, 0)
    errors = total - success
    throughput = total / args.duration

    print("Load test summary")
    print(f"  target rps     : {args.rps}")
    print(f"  achieved rps   : {throughput:.1f}")
    print(f"  requests       : {total}")
    print(f"  success        : {success}")
    print(f"  errors         : {errors} ({errors / total:.2%})")
    print(f"  status counts  : {dict(sorted(statuses.items()))}")
    print(f"  latency p50 ms : {percentile(latencies, 50):.2f}")
    print(f"  latency p95 ms : {percentile(latencies, 95):.2f}")
    print(f"  latency p99 ms : {percentile(latencies, 99):.2f}")
    print(f"  latency mean ms: {statistics.fmean(latencies):.2f}")
    if limiter_latencies:
        print(f"  limiter p50 ms : {percentile(limiter_latencies, 50):.3f}")
        print(f"  limiter p95 ms : {percentile(limiter_latencies, 95):.3f}")
        print(f"  limiter p99 ms : {percentile(limiter_latencies, 99):.3f}")
        print(f"  limiter mean ms: {statistics.fmean(limiter_latencies):.3f}")
    else:
        print("  limiter metrics: no Server-Timing header observed")
    print("  note           : server logs emit limiter_ms per request for the limiter-path metric")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Load generator for GET /v1/quote")
    parser.add_argument(
        "--url",
        default="http://localhost:8080",
        help="Base URL, or comma-separated URLs to spread workers across instances",
    )
    parser.add_argument("--rps", type=int, default=200)
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--workers", type=int, default=50)
    parser.add_argument("--keys", default="scripts/keys.json")
    parser.add_argument("--path", default="/v1/quote")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
