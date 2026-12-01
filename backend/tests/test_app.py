import pytest
from unittest.mock import patch
from app import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client


def test_home(client):
    response = client.get("/")
    assert response.status_code == 200


def test_invalid_route(client):
    response = client.get("/invalid")
    assert response.status_code == 404


@patch("app.TICKETMASTER_API_KEY", None)
def test_missing_api_key(client):
    response = client.get("/api/events?city=Chicago")
    assert response.status_code == 500
    assert response.json["error"] == "API key not configured"


def test_optimize_three_pacing_options(client):
    sample_events = [
        {"id": "1", "name": "Afternoon Show", "date": "2026-12-05", "time": "14:00:00", "lat": 36.16, "lon": -86.78},
        {"id": "2", "name": "Evening Concert", "date": "2026-12-05", "time": "19:30:00", "lat": 36.15, "lon": -86.77},
    ]
    response = client.post("/api/optimize", json={"events": sample_events})
    assert response.status_code == 200

    options = {opt["id"]: opt for opt in response.json["options"]}
    assert set(options.keys()) == {"packed", "balanced", "relaxed"}
    assert len(options["packed"]["days"]) == 1
    assert len(options["balanced"]["days"]) == 1
    assert len(options["relaxed"]["days"]) == 2