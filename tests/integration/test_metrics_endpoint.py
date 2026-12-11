from __future__ import annotations

from httpx import AsyncClient
from tests.helpers import auth, provision


async def test_metrics_endpoint_reports_quote_decision(client: AsyncClient) -> None:
    _, _, key = await provision(client, name="metrics-int", short_window_limit=100)
    response = await client.get("/v1/quote", headers=auth(key["key"]))
    assert response.status_code == 200, response.text

    metrics = await client.get("/metrics")
    assert metrics.status_code == 200, metrics.text
    assert "text/plain" in metrics.headers.get("content-type", "")
    assert (
        'gateway_http_requests_total{method="GET",route="/v1/quote",status="200"}' in metrics.text
    )
    assert 'gateway_limiter_decisions_total{decision="allowed"}' in metrics.text
    assert "gateway_limiter_duration_ms_bucket" in metrics.text
    assert "gateway_limiter_duration_ms_count 1" in metrics.text
