"""
Integration tests for the Blue-Green Release Platform Control Plane & Router.
Uses isolated Blue and Green Flask apps with an isolated SQLite store.
"""

import os
import sys

import pytest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.app import create_app
from dashboard.api.engine import ReleaseEngine
from dashboard.app import create_dashboard_app, create_router_app


@pytest.fixture()
def platform(tmp_path):
    blue_app = create_app(env_name="blue", version_str="1.0.0", git_commit="abc111", port=8001)
    green_app = create_app(env_name="green", version_str="2.0.0", git_commit="def222", port=8002)

    engine = ReleaseEngine(
        base_dir=str(tmp_path),
        infra_dir=ROOT_DIR,
        db_path=str(tmp_path / "release_history.db"),
        vault_db_path=str(tmp_path / "vault.db"),
        vault_key_path=str(tmp_path / "vault.key"),
        blue_client=blue_app.test_client(),
        green_client=green_app.test_client(),
    )
    dash_app = create_dashboard_app(engine)
    router_app = create_router_app(engine)
    return {
        "engine": engine,
        "dash": dash_app.test_client(),
        "router": router_app.test_client(),
        "blue": blue_app.test_client(),
        "green": green_app.test_client(),
    }


def test_dashboard_renders_minimal_shell(platform):
    resp = platform["dash"].get("/")
    assert resp.status_code == 200
    assert b"Blue-Green Release Platform" in resp.data
    assert b"sidenav" in resp.data
    assert b"app-header" in resp.data
    assert b"app-footer" in resp.data
    assert b"liquid-glass.css" in resp.data


def test_progressive_rollout_prometheus_nginx_and_history_endpoints(platform):
    # Prometheus raw metrics scrape
    prom = platform["dash"].get("/api/metrics-raw?target=blue")
    assert prom.status_code == 200
    assert "http_requests_total" in prom.get_json()["raw"]

    # Backend diagnostics health check
    diag = platform["dash"].get("/api/health")
    assert diag.status_code == 200
    assert diag.get_json()["db_healthy"] is True

    # Nginx sync & readback
    ng_sync = platform["dash"].post("/api/nginx/sync", json={"target": "green"})
    assert ng_sync.status_code == 200
    assert ng_sync.get_json()["active_upstream"] == "green"

    # Synchronous progressive rollout 10% -> 50% -> 100%
    roll = platform["dash"].post(
        "/api/progressive-rollout",
        json={"target": "green", "version": "2.4.0", "git_commit": "prog240", "step_delay_s": 0.0, "sync": True},
    )
    assert roll.status_code == 200
    rjson = roll.get_json()
    assert rjson["result"] == "success"
    assert platform["router"].get("/version").get_json()["version"] == "2.4.0"

    # Progressive rollout auto-aborts and rolls back if node is failing
    platform["dash"].post("/api/fault", json={"target": "blue", "action": "fail"})
    abort_roll = platform["dash"].post(
        "/api/progressive-rollout",
        json={"target": "blue", "version": "1.9.9", "step_delay_s": 0.0, "sync": True},
    )
    assert abort_roll.status_code == 409
    assert abort_roll.get_json()["result"] == "rolled_back"
    assert platform["router"].get("/version").get_json()["environment"] == "green"

    # History export & clear
    exp = platform["dash"].get("/api/history/export")
    assert exp.status_code == 200
    assert "PROGRESSIVE_ROLLBACK" in exp.get_data(as_text=True)

    clr = platform["dash"].delete("/api/history")
    assert clr.status_code == 200
    assert clr.get_json()["cleared"] is True


def test_terraform_and_ansible_integrations(platform):
    # Terraform metadata & tfvars (local repo inspection works, CLI actions gated by ConnectionVault)
    tf_info = platform["dash"].get("/api/terraform/info?env=dev")
    assert tf_info.status_code == 200
    tf_json = tf_info.get_json()
    assert "vpc" in tf_json["modules"]
    assert isinstance(tf_json["has_state"], bool)
    assert tf_json["connected"] is False

    # Terraform state resource explorer (0 resources when fresh clone has no tfstate)
    tf_res = platform["dash"].get("/api/terraform/resources?env=dev")
    assert tf_res.status_code == 200
    assert tf_res.get_json()["success"] is True

    # Disconnected Terraform & Ansible execution endpoints MUST fail closed with 412 (zero mocks)
    tf_val_disconnected = platform["dash"].get("/api/terraform/validate?env=dev")
    assert tf_val_disconnected.status_code == 412
    assert tf_val_disconnected.get_json()["connected"] is False

    ans_ping_disconnected = platform["dash"].get("/api/ansible/ping")
    assert ans_ping_disconnected.status_code == 412
    assert ans_ping_disconnected.get_json()["connected"] is False

    ans_run_disconnected = platform["dash"].post(
        "/api/ansible/run",
        json={"playbook": "cloud_deploy.yml", "deploy_env": "green", "app_version": "2.6.0"},
    )
    assert ans_run_disconnected.status_code == 412
    assert ans_run_disconnected.get_json()["connected"] is False

    # Connect Terraform (when terraform binary & .terraform modules are initialized) and run real validate
    if tf_json["available"] and tf_json["initialized"]:
        conn_tf = platform["dash"].post(
            "/api/connections/terraform/connect",
            json={"env": "dev", "workspace": "default"},
        )
        assert conn_tf.status_code == 200
        assert conn_tf.get_json()["connected"] is True

        tf_val = platform["dash"].get("/api/terraform/validate?env=dev")
        assert tf_val.status_code == 200
        assert tf_val.get_json()["valid"] is True

    # Ansible read-only playbook source inspection still works
    ans_ov = platform["dash"].get("/api/ansible/overview")
    assert ans_ov.status_code == 200
    playbooks = ans_ov.get_json()["playbooks"]
    assert any(p["filename"] == "cloud_deploy.yml" for p in playbooks)

    ans_pb = platform["dash"].get("/api/ansible/playbook?name=cloud_deploy.yml")
    assert ans_pb.status_code == 200
    assert "Cloud Blue-Green Deploy" in ans_pb.get_json()["content"]


def test_overview_isolates_blue_and_green_clusters(platform):
    data = platform["dash"].get("/api/overview").get_json()
    assert data["mode"] == "blue"
    assert data["blue_weight"] == 100
    assert data["blue"]["environment"] == "blue"
    assert data["blue"]["version"] == "1.0.0"
    assert data["green"]["environment"] == "green"
    assert data["green"]["version"] == "2.0.0"


def test_smoke_test_checks_all_five_endpoints(platform):
    res = platform["dash"].post("/api/smoke-test", json={"target": "green"})
    assert res.status_code == 200
    body = res.get_json()
    assert body["passed"] is True
    assert len(body["checks"]) == 5
    assert all(c["passed"] for c in body["checks"])


def test_health_guard_blocks_cutover_to_unhealthy_node(platform):
    platform["dash"].post("/api/fault", json={"target": "green", "action": "fail"})
    blocked = platform["dash"].post("/api/split", json={"blue_weight": 0})
    assert blocked.status_code == 409
    assert "blocked" in blocked.get_json()["error"].lower()

    platform["dash"].post("/api/fault", json={"target": "green", "action": "recover"})
    allowed = platform["dash"].post("/api/split", json={"blue_weight": 0})
    assert allowed.status_code == 200
    assert allowed.get_json()["green_weight"] == 100


def test_canary_load_distribution_and_router_headers(platform):
    res = platform["dash"].post("/api/split", json={"blue_weight": 50})
    assert res.status_code == 200

    burst = platform["dash"].post("/api/load-test", json={"count": 40}).get_json()
    assert burst["requests"] == 40
    assert burst["blue_hits"] > 0
    assert burst["green_hits"] > 0
    assert burst["success_2xx"] == 40

    routed = platform["router"].get("/version")
    assert routed.status_code == 200
    assert routed.headers.get("X-Release-Target") in ("blue", "green")
