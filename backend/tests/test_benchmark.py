"""benchmark.py helpers and the Server-Timing header it reads."""
import httpx

from benchmark import percentile, server_ms, summary


def test_every_response_says_how_long_the_server_worked(client):
    r = client.get("/rules")
    assert r.status_code == 200
    assert r.headers["server-timing"].startswith("app;dur=")
    assert server_ms(r) >= 0


def test_server_ms_without_header():
    assert server_ms(httpx.Response(200)) is None


def test_percentiles():
    values = list(range(1, 101))         # 1..100
    assert percentile(values, 50) == 50.5
    assert percentile(values, 100) == 100
    assert percentile([], 95) is None
    s = summary([10, 20, 30])
    assert s["n"] == 3 and s["mean"] == 20 and s["max"] == 30
    assert summary([])["mean"] is None
