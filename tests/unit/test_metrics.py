from __future__ import annotations

from collections.abc import Iterator

import pytest
from httpx import AsyncClient

from app.core import metrics


@pytest.fixture(autouse=True)
def _reset_metrics() -> Iterator[None]:
    metrics.reset()
    yield
    metrics.reset()


def test_counters_are_rendered_with_labels() -> None:
    metrics.record_request("GET", "/v1/quote", 200)
    metrics.record_request("GET", "/v1/quote", 200)
    metrics.record_request("GET", "/v1/quote", 429)
    metrics.record_decision("allowed")
    metrics.record_decision("rate_limited")

    rendered = metrics.render()

    assert 'gateway_http_requests_total{method="GET",route="/v1/quote",status="200"} 2' in rendered
    assert 'gateway_http_requests_total{method="GET",route="/v1/quote",status="429"} 1' in rendered
    assert 'gateway_limiter_decisions_total{decision="allowed"} 1' in rendered
    assert 'gateway_limiter_decisions_total{decision="rate_limited"} 1' in rendered


def test_limiter_histogram_buckets_are_cumulative() -> None:
    for value in (3.0, 12.0, 5000.0, 9999.0):
        metrics.observe_limiter_ms(value)

    rendered = metrics.render()

    assert 'gateway_limiter_duration_ms_bucket{le="5"} 1' in rendered
    assert 'gateway_limiter_duration_ms_bucket{le="10"} 1' in rendered
    assert 'gateway_limiter_duration_ms_bucket{le="25"} 2' in rendered
    assert 'gateway_limiter_duration_ms_bucket{le="5000"} 3' in rendered
    assert 'gateway_limiter_duration_ms_bucket{le="+Inf"} 4' in rendered
    assert "gateway_limiter_duration_ms_count 4" in rendered


def test_reset_clears_state() -> None:
    metrics.record_request("GET", "/v1/quote", 200)
    metrics.observe_limiter_ms(5.0)
    metrics.reset()

    rendered = metrics.render()

    assert "gateway_http_requests_total{" not in rendered
    assert "gateway_limiter_duration_ms_count 0" in rendered


async def test_metrics_endpoint_exposes_scraped_requests(client: AsyncClient) -> None:
    await client.get("/healthz")

    response = await client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert 'route="/healthz",status="200"} 1' in response.text
    assert 'gateway_limiter_duration_ms_bucket{le="+Inf"}' in response.text
