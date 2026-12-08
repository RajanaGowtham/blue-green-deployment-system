"""
Unit tests for the Cloud Release Platform Flask application.

Tests cover all endpoints and the failure simulation flow.
"""

import json
import sys
import os

import pytest

# Ensure the app directory is on sys.path so we can import from it
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "app"))

from app import create_app  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture()
def app():
    """Create a fresh application instance for each test."""
    # Reset failure mode between tests by reimporting module-level state
    import app as app_module
    app_module._failure_mode = False
    application = create_app()
    application.config["TESTING"] = True
    yield application


@pytest.fixture()
def client(app):
    """Flask test client."""
    return app.test_client()


# ---------------------------------------------------------------------------
# Homepage
# ---------------------------------------------------------------------------
class TestHomepage:
    def test_homepage_returns_200(self, client):
        resp = client.get("/")
        assert resp.status_code == 200

    def test_homepage_contains_app_name(self, client):
        resp = client.get("/")
        assert b"Cloud Release Platform" in resp.data

    def test_homepage_contains_version(self, client):
        resp = client.get("/")
        # Default version is 1.0.0
        assert b"1.0.0" in resp.data

    def test_homepage_contains_environment(self, client):
        resp = client.get("/")
        # Default environment is blue; template renders it uppercased
        assert b"BLUE" in resp.data


# ---------------------------------------------------------------------------
# /health
# ---------------------------------------------------------------------------
class TestHealth:
    def test_health_returns_200(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200

    def test_health_json_fields(self, client):
        data = client.get("/health").get_json()
        assert data["status"] == "healthy"
        assert "environment" in data
        assert "version" in data
        assert "timestamp" in data
        assert "uptime_seconds" in data

    def test_health_returns_503_in_failure_mode(self, client):
        client.post("/simulate-failure")
        resp = client.get("/health")
        assert resp.status_code == 503
        assert resp.get_json()["status"] == "unhealthy"


# ---------------------------------------------------------------------------
# /version
# ---------------------------------------------------------------------------
class TestVersion:
    def test_version_returns_200(self, client):
        resp = client.get("/version")
        assert resp.status_code == 200

    def test_version_json_fields(self, client):
        data = client.get("/version").get_json()
        assert "version" in data
        assert "git_commit" in data
        assert "build_date" in data
        assert "environment" in data


# ---------------------------------------------------------------------------
# /metrics
# ---------------------------------------------------------------------------
class TestMetrics:
    def test_metrics_returns_200(self, client):
        resp = client.get("/metrics")
        assert resp.status_code == 200

    def test_metrics_contains_prometheus_data(self, client):
        # Hit another endpoint first so counters are populated
        client.get("/health")
        resp = client.get("/metrics")
        body = resp.data.decode()
        assert "http_requests_total" in body
        assert "http_request_duration_seconds" in body
        assert "app_info" in body
        assert "app_up" in body


# ---------------------------------------------------------------------------
# /simulate-failure & /simulate-recovery
# ---------------------------------------------------------------------------
class TestFailureSimulation:
    def test_simulate_failure_activates(self, client):
        resp = client.post("/simulate-failure")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["failure_mode"] is True

    def test_simulate_recovery_deactivates(self, client):
        client.post("/simulate-failure")
        resp = client.post("/simulate-recovery")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["failure_mode"] is False

    def test_full_failure_recovery_flow(self, client):
        # 1. App starts healthy
        assert client.get("/health").status_code == 200

        # 2. Activate failure
        client.post("/simulate-failure")
        health_resp = client.get("/health")
        assert health_resp.status_code == 503
        assert health_resp.get_json()["status"] == "unhealthy"

        # 3. Recover
        client.post("/simulate-recovery")
        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        assert health_resp.get_json()["status"] == "healthy"


# ---------------------------------------------------------------------------
# /api/status
# ---------------------------------------------------------------------------
class TestApiStatus:
    def test_api_status_returns_200(self, client):
        resp = client.get("/api/status")
        assert resp.status_code == 200

    def test_api_status_json_fields(self, client):
        data = client.get("/api/status").get_json()
        expected_keys = [
            "app_name",
            "version",
            "environment",
            "git_commit",
            "deployment_timestamp",
            "uptime_seconds",
            "failure_mode",
            "status",
            "timestamp",
        ]
        for key in expected_keys:
            assert key in data, f"Missing key: {key}"

    def test_api_status_reflects_failure_mode(self, client):
        client.post("/simulate-failure")
        data = client.get("/api/status").get_json()
        assert data["failure_mode"] is True
        assert data["status"] == "unhealthy"

        client.post("/simulate-recovery")
        data = client.get("/api/status").get_json()
        assert data["failure_mode"] is False
        assert data["status"] == "healthy"
