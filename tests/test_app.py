import fakeredis
import psycopg
import redis

from api.auth.auth import get_redis
from api.main import api


def test_no_cors_headers(client):
    """The browser only talks to the frontend's own origin (/api proxy): no CORS needed."""
    response = client.options(
        "/auth/me",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in response.headers


def test_redis_down_returns_503(client, google_claims):
    server = fakeredis.FakeServer()
    server.connected = False
    api.dependency_overrides[get_redis] = lambda: fakeredis.FakeRedis(server=server)

    response = client.post("/auth/google", json={"credential": "valid-token"})
    assert response.status_code == 503
    assert response.json() == {"detail": "Unavailable service"}

    client.cookies.set("session", "abc")
    assert client.get("/auth/me").status_code == 503


def test_redis_timeout_returns_503(client):
    class HangingRedis:
        def get(self, key):
            raise redis.TimeoutError("Timeout reading from socket")

    api.dependency_overrides[get_redis] = lambda: HangingRedis()
    client.cookies.set("session", "abc")

    response = client.get("/auth/me")
    assert response.status_code == 503
    assert response.json() == {"detail": "Unavailable service"}


def test_postgres_down_returns_503(client, google_claims, monkeypatch):
    def down(_claims):
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr("api.auth.auth.upsert_user", down)
    response = client.post("/auth/google", json={"credential": "valid-token"})
    assert response.status_code == 503
    assert "set-cookie" not in response.headers
