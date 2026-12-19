"""API key access for assistants and widgets, plus the summary endpoint."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from kcallm.app import create_app
from kcallm.keys import digest, load_keys

WRITE_KEY = "write-key-for-tests-only"
READ_KEY = "read-key-for-tests-only"
SUMMARY_KEY = "summary-key-for-tests-only"
DAY = "2026-12-17"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("KCALLM_PRIVATE_DIR", str(tmp_path / "private"))
    monkeypatch.setenv("KCALLM_ALLOWED_HOSTS", "testserver")
    monkeypatch.setenv(
        "KCALLM_API_KEYS",
        f"claude:write:{digest(WRITE_KEY)},reader:read:{digest(READ_KEY)},"
        f"widget:summary:{digest(SUMMARY_KEY)}",
    )
    return TestClient(create_app(tmp_path, include_ai=False))


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


FOOD = {
    "name": "Oats",
    "basis_amount": "100",
    "basis_unit": "g",
    "nutrients": {"kcal": "375", "protein": "11", "carbohydrates": "60", "fat": "8"},
}


def test_requests_without_a_key_are_unchanged(client: TestClient) -> None:
    assert client.get("/api/foods").status_code == 200


def test_unknown_or_malformed_keys_are_refused(client: TestClient) -> None:
    for headers in (bearer("wrong"), {"Authorization": f"Basic {WRITE_KEY}"}, bearer("")):
        response = client.get("/api/foods", headers=headers)
        assert response.status_code == 401
    assert client.get("/api/summary", params={"key": "wrong"}).status_code == 401
    assert client.get("/api/summary", params={"key": ""}).status_code == 401


def test_write_key_logs_food(client: TestClient) -> None:
    food = client.post("/api/foods", json=FOOD, headers=bearer(WRITE_KEY)).json()
    line = {"food_id": food["id"], "food_revision": food["revision"], "quantity": "50", "unit": "g"}
    body = {"request_id": "6f1d9a4e-1111-4222-8333-944455556666", "date": DAY, "items": [line]}
    day = client.post("/api/diary/confirm", json=body, headers=bearer(WRITE_KEY))
    assert day.status_code == 200, day.text
    assert day.json()["totals"]["kcal"] == "187.5"


def test_write_key_cannot_reach_whole_database_or_ai_settings(client: TestClient) -> None:
    for method, path in (
        ("GET", "/api/export"),
        ("POST", "/api/restore"),
        ("POST", "/api/restore/preview"),
        ("GET", "/api/ai/status"),
    ):
        response = client.request(method, path, headers=bearer(WRITE_KEY), json={})
        assert response.status_code == 403, (method, path)


def test_read_key_is_read_only(client: TestClient) -> None:
    assert client.get("/api/foods", headers=bearer(READ_KEY)).status_code == 200
    assert client.post("/api/foods", json=FOOD, headers=bearer(READ_KEY)).status_code == 403


def test_summary_key_only_reads_the_summary(client: TestClient) -> None:
    assert client.get("/api/summary", headers=bearer(SUMMARY_KEY)).status_code == 200
    assert client.get("/api/summary", params={"key": SUMMARY_KEY}).status_code == 200
    for method, path in (
        ("GET", "/api/foods"),
        ("GET", "/api/diary"),
        ("GET", "/api/settings"),
        ("POST", "/api/foods"),
        ("POST", "/api/summary"),
    ):
        for auth in ({"headers": bearer(SUMMARY_KEY)}, {"params": {"key": SUMMARY_KEY}}):
            response = client.request(method, path, json=FOOD, **auth)
            assert response.status_code == 403, (method, path, auth)


def test_query_key_only_reads_the_summary_whatever_its_scope(client: TestClient) -> None:
    # Query strings leak into logs and history, so any key there is summary-only.
    for key in (READ_KEY, WRITE_KEY):
        assert client.get("/api/summary", params={"key": key}).status_code == 200
        assert client.get("/api/foods", params={"key": key}).status_code == 403
        assert client.post("/api/foods", json=FOOD, params={"key": key}).status_code == 403


def test_summary_reports_totals_goals_and_remaining(client: TestClient) -> None:
    settings = client.get("/api/settings").json()
    settings["effective_from"] = DAY
    settings["goals"] = {"kcal": "2000", "protein": "150"}
    assert client.put("/api/settings", json=settings).status_code == 200
    food = client.post("/api/foods", json=FOOD).json()
    line = {"food_id": food["id"], "food_revision": food["revision"]}
    line |= {"quantity": "100", "unit": "g"}
    body = {"request_id": "6f1d9a4e-2222-4222-8333-944455556666", "date": DAY, "items": [line]}
    assert client.post("/api/diary/confirm", json=body).status_code == 200

    summary = client.get("/api/summary", params={"date": DAY, "key": SUMMARY_KEY}).json()
    assert summary["date"] == DAY
    assert summary["entries"] == 1
    assert summary["totals"]["kcal"] == "375"
    assert summary["goals"]["kcal"] == "2000"
    assert summary["remaining"]["kcal"] == "1625"
    assert summary["remaining"]["protein"] == "139"
    # Without a date it reports today in the configured timezone.
    assert client.get("/api/summary").status_code == 200


def test_malformed_key_configuration_fails_loudly() -> None:
    for raw in ("claude:admin:" + "a" * 64, "claude:write:short", "a:b", "x:read:" + "A" * 64):
        with pytest.raises(ValueError):
            load_keys(raw)
    assert load_keys(" , ") == []


def test_only_write_key_can_preview_and_confirm_goals(client: TestClient) -> None:
    patch = {"changes": {"protein": {"value": "1", "direction": "min"}}}
    for path in ("/api/goals/preview", "/api/goals/confirm"):
        for key in (READ_KEY, SUMMARY_KEY):
            assert client.post(path, headers=bearer(key), json=patch).status_code == 403
    response = client.post("/api/goals/preview", headers=bearer(WRITE_KEY), json=patch)
    assert response.status_code == 200
    token = {"preview_id": response.json()["preview_id"]}
    saved = client.post("/api/goals/confirm", headers=bearer(WRITE_KEY), json=token)
    assert saved.status_code == 200
    assert saved.json()["goals"]["protein"] == "1"
