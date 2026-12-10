from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Iterable

LatencyBuckets = tuple[float, ...]

LATENCY_BUCKETS_MS: LatencyBuckets = (
    1.0,
    2.0,
    5.0,
    10.0,
    25.0,
    50.0,
    100.0,
    250.0,
    500.0,
    1000.0,
    2500.0,
    5000.0,
)

_lock = threading.Lock()
_requests: Counter[tuple[str, str, str]] = Counter()
_decisions: Counter[str] = Counter()
_latency_buckets: list[int] = [0] * len(LATENCY_BUCKETS_MS)
_latency_sum_ms = 0.0
_latency_count = 0


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_labels(labels: Iterable[tuple[str, str]]) -> str:
    pairs = list(labels)
    if not pairs:
        return ""
    inner = ",".join(f'{name}="{_escape_label(value)}"' for name, value in pairs)
    return "{" + inner + "}"


def _format_bucket_bound(value: float) -> str:
    return f"{value:g}"


def record_request(method: str, route: str, status_code: int) -> None:
    with _lock:
        _requests[(method, route, str(status_code))] += 1


def record_decision(decision: str) -> None:
    with _lock:
        _decisions[decision] += 1


def observe_limiter_ms(value_ms: float) -> None:
    global _latency_sum_ms, _latency_count
    value = max(value_ms, 0.0)
    with _lock:
        _latency_sum_ms += value
        _latency_count += 1
        for index, bound in enumerate(LATENCY_BUCKETS_MS):
            if value <= bound:
                _latency_buckets[index] += 1


def reset() -> None:
    global _latency_sum_ms, _latency_count
    with _lock:
        _requests.clear()
        _decisions.clear()
        _latency_sum_ms = 0.0
        _latency_count = 0
        for index in range(len(_latency_buckets)):
            _latency_buckets[index] = 0


def _render_requests() -> list[str]:
    lines = [
        "# HELP gateway_http_requests_total Total HTTP requests handled.",
        "# TYPE gateway_http_requests_total counter",
    ]
    for (method, route, status), value in sorted(_requests.items()):
        labels = _format_labels((("method", method), ("route", route), ("status", status)))
        lines.append(f"gateway_http_requests_total{labels} {value}")
    return lines


def _render_decisions() -> list[str]:
    lines = [
        "# HELP gateway_limiter_decisions_total Limiter decisions by outcome.",
        "# TYPE gateway_limiter_decisions_total counter",
    ]
    for decision, value in sorted(_decisions.items()):
        labels = _format_labels((("decision", decision),))
        lines.append(f"gateway_limiter_decisions_total{labels} {value}")
    return lines


def _render_limiter_latency() -> list[str]:
    lines = [
        "# HELP gateway_limiter_duration_ms Limiter path duration in milliseconds.",
        "# TYPE gateway_limiter_duration_ms histogram",
    ]
    for index, bound in enumerate(LATENCY_BUCKETS_MS):
        bucket_labels = _format_labels((("le", _format_bucket_bound(bound)),))
        lines.append(f"gateway_limiter_duration_ms_bucket{bucket_labels} {_latency_buckets[index]}")
    inf_labels = _format_labels((("le", "+Inf"),))
    lines.append(f"gateway_limiter_duration_ms_bucket{inf_labels} {_latency_count}")
    lines.append(f"gateway_limiter_duration_ms_sum {_latency_sum_ms:.3f}")
    lines.append(f"gateway_limiter_duration_ms_count {_latency_count}")
    return lines


def render() -> str:
    """Render the current metrics in the Prometheus text exposition format."""
    with _lock:
        lines = [*_render_requests(), *_render_decisions(), *_render_limiter_latency()]
    return "\n".join(lines) + "\n"
