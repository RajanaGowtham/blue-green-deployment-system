"""
Integration & unit tests for the real DevOps tool connectors, encrypted ConnectionVault,
412 fail-closed gating (zero mocks), and multi-tool automated deployment pipeline.
"""

import json
import os
import sqlite3
import sys
from types import SimpleNamespace

import pytest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import ansible_runner
import devops_stack
import docker_manager
import real_integrations
from app.app import create_app
from dashboard.api.engine import ReleaseEngine
from dashboard.app import create_dashboard_app


class FakeHTTPResponse:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")
        self.ok = 200 <= status_code < 400
        self.headers = {"Location": "http://127.0.0.1:8085/queue/item/42/"}

    def json(self):
        if self._json is not None:
            return self._json
        return json.loads(self.text or "{}")


def _make_isolated_platform(tmp_path):
    blue_app = create_app(env_name="blue", version_str="1.0.0", git_commit="b100", port=8001)
    green_app = create_app(env_name="green", version_str="2.0.0", git_commit="g200", port=8002)
    engine = ReleaseEngine(
        base_dir=str(tmp_path),
        infra_dir=ROOT_DIR,
        db_path=str(tmp_path / "release_history.db"),
        vault_db_path=str(tmp_path / "vault.db"),
        vault_key_path=str(tmp_path / "vault.key"),
        blue_client=blue_app.test_client(),
        green_client=green_app.test_client(),
    )
    dash = create_dashboard_app(engine).test_client()
    return engine, dash


def test_vault_encryption_redaction_and_tamper_detection(tmp_path):
    db_path = str(tmp_path / "vault.db")
    key_path = str(tmp_path / "vault.key")
    vault = real_integrations.ConnectionVault(base_dir=ROOT_DIR, db_path=db_path, key_path=key_path)

    token = vault._encrypt('{"api_token":"super-secret-token-999"}')
    assert "super-secret-token-999" not in token
    assert vault._decrypt(token) == '{"api_token":"super-secret-token-999"}'

    tampered = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    with pytest.raises(ValueError, match="Vault integrity check failed"):
        vault._decrypt(tampered)


def test_stripped_mocks_have_no_fake_handlers_or_fake_data(tmp_path, monkeypatch):
    for removed in ("JenkinsHandler", "PrometheusHandler", "GrafanaHandler", "NagiosHandler"):
        assert not hasattr(devops_stack, removed)

    def fail_subprocess(*args, **kwargs):
        raise FileNotFoundError("docker daemon not installed/running")

    monkeypatch.setattr(docker_manager.subprocess, "run", fail_subprocess)
    doc = docker_manager.get_containers()
    assert doc["online"] is False
    assert doc["containers"] == []

    monkeypatch.setattr(real_integrations.subprocess, "run", fail_subprocess)
    vault = real_integrations.ConnectionVault(
        base_dir=ROOT_DIR,
        db_path=str(tmp_path / "vault.db"),
        key_path=str(tmp_path / "vault.key"),
    )
    ok, ping_res = vault.ansible_ping_real()
    assert ok is False
    assert "error" in ping_res or ping_res.get("connected") is False


def test_disconnected_endpoints_fail_closed_412(tmp_path):
    _, dash = _make_isolated_platform(tmp_path)

    conns_res = dash.get("/api/connections")
    assert conns_res.status_code == 200
    conns = conns_res.get_json()["connections"]
    assert len(conns) == 8
    assert all(c["connected"] is False for c in conns)

    doc_r = dash.get("/api/docker/containers")
    assert doc_r.status_code in (200, 412)
    assert doc_r.get_json().get("online") is False

    gated_gets = [
        "/api/aws/overview",
        "/api/jenkins/jobs",
        "/api/jenkins/details?job=blue-green-deployment",
        "/api/prometheus/targets",
        "/api/prometheus/query?query=up",
        "/api/grafana/overview",
        "/api/nagios/status",
        "/api/ansible/ping",
        "/api/terraform/validate?env=dev",
    ]
    for endpoint in gated_gets:
        r = dash.get(endpoint)
        assert r.status_code == 412, f"{endpoint} returned {r.status_code} instead of 412"
        assert r.get_json().get("connected") is False

    gated_posts = [
        ("/api/docker/compose", {"action": "up"}),
        ("/api/jenkins/build", {"job": "blue-green-deployment"}),
        ("/api/jenkins/provision", {"job": "blue-green-deployment"}),
        ("/api/grafana/provision", {}),
        ("/api/nagios/recheck", {"host": "app-blue"}),
        ("/api/ansible/run", {"playbook": "cloud_deploy.yml"}),
        ("/api/terraform/plan", {"env": "dev"}),
        ("/api/terraform/apply", {"env": "dev", "confirm": True}),
    ]
    for endpoint, body in gated_posts:
        r = dash.post(endpoint, json=body)
        assert r.status_code == 412, f"{endpoint} returned {r.status_code} instead of 412"
        assert r.get_json().get("connected") is False


def test_all_eight_tool_connections_and_automation_pipeline(tmp_path, monkeypatch):
    engine, dash = _make_isolated_platform(tmp_path)

    def fake_subprocess(cmd, *args, **kwargs):
        joined = " ".join(str(x) for x in cmd)
        if "sts" in joined and "get-caller-identity" in joined:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({
                    "Account": "036281891115",
                    "Arn": "arn:aws:iam::036281891115:user/Blue-green",
                    "UserId": "AIDATESTUSER123",
                }),
                stderr="",
            )
        if "ecr" in joined and "get-login-password" in joined:
            return SimpleNamespace(returncode=0, stdout="mock-ecr-jwt-token\n", stderr="")
        if "ecr" in joined and "describe-repositories" in joined:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"repositories": [{"repositoryName": "cloud-release-platform"}]}), stderr="")
        if "ec2" in joined and "describe-instances" in joined:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"Reservations": []}), stderr="")
        if "s3api" in joined:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"Buckets": []}), stderr="")
        if "terraform" in joined and "version" in joined:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"terraform_version": "1.17.1"}), stderr="")
        if "terraform" in joined and ("validate" in joined or "init" in joined):
            return SimpleNamespace(returncode=0, stdout=json.dumps({"valid": True, "error_count": 0}), stderr="")
        if "terraform" in joined and "plan" in joined:
            return SimpleNamespace(returncode=0, stdout="Plan: 1 to add, 0 to change, 0 to destroy.", stderr="")
        if "docker" in joined and "info" in joined:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"ServerVersion": "29.10.1", "Name": "docker-desktop", "ContainersRunning": 2}), stderr="")
        if "docker" in joined and "ps" in joined:
            line = json.dumps({"ID": "abc123def456", "Names": "blue-app", "Image": "python:3.12", "State": "running", "Status": "Up 2 minutes", "Ports": "0.0.0.0:8001->8001/tcp"})
            return SimpleNamespace(returncode=0, stdout=line + "\n", stderr="")
        if "ansible-playbook" in joined or ("ansible" in joined and "cloud_deploy.yml" in joined):
            return SimpleNamespace(returncode=0, stdout="PLAY RECAP *********************************************************************\n127.0.0.1 : ok=3 changed=1 unreachable=0 failed=0", stderr="")
        if "ansible" in joined and "ping" in joined:
            return SimpleNamespace(returncode=0, stdout='127.0.0.1 | SUCCESS => {"ping": "pong"}', stderr="")
        if "ansible" in joined and "--version" in joined:
            return SimpleNamespace(returncode=0, stdout="ansible [core 2.16.4]", stderr="")
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    def fake_request(method, url, **kwargs):
        u = str(url)
        # Jenkins
        if ":8085/whoAmI/api/json" in u:
            return FakeHTTPResponse(200, {"name": "admin", "authenticated": True})
        if ":8085/crumbIssuer/api/json" in u:
            return FakeHTTPResponse(200, {"crumbRequestField": "Jenkins-Crumb", "crumb": "test-crumb-123"})
        if ":8085/createItem" in u or ":8085/job/blue-green-deployment/config.xml" in u:
            return FakeHTTPResponse(200, {"created": True}, text="<flow-definition/>")
        if ":8085/job/blue-green-deployment/buildWithParameters" in u or ":8085/job/blue-green-deployment/build" in u:
            return FakeHTTPResponse(201, {"queued": True})
        if ":8085/job/blue-green-deployment/api/json" in u:
            return FakeHTTPResponse(200, {
                "name": "blue-green-deployment",
                "url": "http://127.0.0.1:8085/job/blue-green-deployment/",
                "color": "blue",
                "inQueue": False,
                "lastBuild": {"number": 7, "result": "SUCCESS", "building": False, "url": "http://127.0.0.1:8085/job/blue-green-deployment/7/"},
                "builds": [{"number": 7, "result": "SUCCESS"}],
            })
        if ":8085/job/blue-green-deployment/7/consoleText" in u:
            return FakeHTTPResponse(200, text="[Pipeline] Start of Pipeline\nFinished: SUCCESS")
        if ":8085/api/json" in u:
            return FakeHTTPResponse(200, {"mode": "NORMAL", "nodeDescription": "the Jenkins controller's built-in node", "jobs": [{"name": "blue-green-deployment", "color": "blue", "url": "http://127.0.0.1:8085/job/blue-green-deployment/"}]})

        # Prometheus
        if ":9090/-/ready" in u or ":9090/-/healthy" in u or ":9090/api/v1/status/buildinfo" in u or ":9090/api/v1/status/runtimeinfo" in u:
            return FakeHTTPResponse(200, {"status": "success", "data": {"version": "2.53.0", "storageRetention": "15d"}}, text="Prometheus Server is Healthy.")
        if ":9090/api/v1/targets" in u:
            return FakeHTTPResponse(200, {
                "status": "success",
                "data": {
                    "activeTargets": [
                        {"labels": {"job": "blue-cluster", "instance": "host.docker.internal:8001"}, "scrapePool": "blue-cluster", "scrapeUrl": "http://host.docker.internal:8001/metrics", "health": "up", "lastScrapeDuration": 0.004, "lastError": ""},
                    ]
                },
            })
        if ":9090/api/v1/query" in u:
            return FakeHTTPResponse(200, {"status": "success", "data": {"resultType": "vector", "result": [{"metric": {"job": "blue-cluster"}, "value": [1733600000, "1"]}]}})

        # Grafana
        if ":3000/api/org" in u:
            return FakeHTTPResponse(200, {"id": 1, "name": "Main Org."})
        if ":3000/api/search" in u:
            return FakeHTTPResponse(200, [{"id": 1, "uid": "bg-main", "title": "Blue-Green Live Dashboard", "url": "/d/bg-main"}])
        if ":3000/api/datasources" in u:
            return FakeHTTPResponse(200, [{"id": 1, "name": "Prometheus", "type": "prometheus"}])
        if ":3000/api/dashboards/db" in u:
            return FakeHTTPResponse(200, {"id": 1, "status": "success", "uid": "bg-main", "url": "/d/bg-main"})

        # Nagios CGI
        if ":8089/nagios/cgi-bin/statusjson.cgi" in u:
            if "programstatus" in u:
                return FakeHTTPResponse(200, {"data": {"programstatus": {"version": "4.5.2", "nagios_pid": 123}}})
            if "servicelist" in u:
                return FakeHTTPResponse(200, {
                    "data": {
                        "servicelist": {
                            "app-blue": {"HTTP Health": {"status": 2, "plugin_output": "HTTP OK: HTTP/1.1 200 OK", "execution_time": 0.003}}
                        }
                    }
                })
            return FakeHTTPResponse(200, {
                "data": {
                    "hostlist": {
                        "app-blue": {"status": 2, "address": "127.0.0.1", "plugin_output": "PING OK - Packet loss = 0%", "execution_time": 0.002},
                        "app-green": {"status": 2, "address": "127.0.0.1", "plugin_output": "PING OK - Packet loss = 0%", "execution_time": 0.003},
                    }
                }
            })
        if ":8089/nagios/cgi-bin/cmd.cgi" in u:
            return FakeHTTPResponse(200, text="Your command request was successfully submitted to Nagios for processing.")

        return FakeHTTPResponse(404, {"error": f"unhandled URL {u}"})

    monkeypatch.setattr(real_integrations.subprocess, "run", fake_subprocess)
    monkeypatch.setattr(real_integrations.requests, "get", lambda url, **kw: fake_request("GET", url, **kw))
    monkeypatch.setattr(real_integrations.requests, "post", lambda url, **kw: fake_request("POST", url, **kw))
    monkeypatch.setattr(real_integrations.requests, "request", fake_request)
    monkeypatch.setattr(
        real_integrations.requests.Session,
        "request",
        lambda self, method, url, **kw: fake_request(method, url, **kw),
    )

    # Connect all 8 tools
    connect_payloads = {
        "aws": {"auth_mode": "keys", "access_key_id": "AKIAEXAMPLE123", "secret_access_key": "secret-aws-key", "region": "us-east-1"},
        "terraform": {"env": "dev", "tf_cloud_org": ""},
        "docker": {"host": "", "registry": "https://index.docker.io/v1/", "username": "devuser", "password": "docker-secret-password"},
        "jenkins": {"url": "http://127.0.0.1:8085", "username": "admin", "api_token": "jenkins-secret-token"},
        "prometheus": {"url": "http://127.0.0.1:9090", "auth_type": "none"},
        "grafana": {"url": "http://127.0.0.1:3000", "auth_type": "basic", "username": "admin", "password": "grafana-secret-password"},
        "nagios": {"url": "http://127.0.0.1:8089", "username": "nagiosadmin", "password": "nagios-secret-password"},
        "ansible": {"execution_mode": "docker", "ssh_user": "ec2-user", "hosts": "127.0.0.1", "ssh_private_key": "-----BEGIN OPENSSH PRIVATE KEY-----\ntest\n-----END OPENSSH PRIVATE KEY-----"},
    }
    for tool, payload in connect_payloads.items():
        res = dash.post(f"/api/connections/{tool}/connect", json=payload)
        assert res.status_code == 200, f"Connect failed for {tool}: {res.get_json()}"
        body = res.get_json()
        assert body["connected"] is True

    # Confirm listing never leaks encrypted secrets in cleartext
    listed = dash.get("/api/connections").get_json()
    assert len(listed["connections"]) == 8
    raw_dump = json.dumps(listed)
    assert "secret-aws-key" not in raw_dump
    assert "jenkins-secret-token" not in raw_dump
    assert "grafana-secret-password" not in raw_dump
    assert "nagios-secret-password" not in raw_dump
    assert "docker-secret-password" not in raw_dump

    # Confirm raw SQLite encrypted blob hides secrets
    with sqlite3.connect(str(tmp_path / "vault.db")) as conn:
        rows = conn.execute("SELECT * FROM tool_connections").fetchall()
        assert len(rows) == 8
        serialized_rows = json.dumps(rows)
        for secret_val in ("secret-aws-key", "jenkins-secret-token", "grafana-secret-password", "nagios-secret-password", "docker-secret-password"):
            assert secret_val not in serialized_rows

    # Verify real operational endpoints across tools
    aws_ov = dash.get("/api/aws/overview")
    assert aws_ov.status_code == 200

    j_jobs = dash.get("/api/jenkins/jobs")
    assert j_jobs.status_code == 200
    assert j_jobs.get_json().get("connected") is True
    assert len(j_jobs.get_json().get("jobs", [])) >= 1

    assert dash.post("/api/jenkins/provision", json={"job": "blue-green-deployment"}).status_code == 200
    assert dash.post("/api/jenkins/build", json={"job": "blue-green-deployment"}).status_code == 200

    p_targ = dash.get("/api/prometheus/targets")
    assert p_targ.status_code == 200
    assert p_targ.get_json().get("status") == "success"

    p_qry = dash.get("/api/prometheus/query?query=up")
    assert p_qry.status_code == 200
    assert p_qry.get_json().get("status") == "success"

    g_ov = dash.get("/api/grafana/overview")
    assert g_ov.status_code == 200
    assert g_ov.get_json().get("connected") is True
    assert dash.post("/api/grafana/provision").status_code == 200

    nag = dash.get("/api/nagios/status")
    assert nag.status_code == 200
    nag_json = nag.get_json()
    assert nag_json.get("connected") is True
    assert nag_json.get("hosts_up") == 2 or len(nag_json.get("hosts", {})) == 2

    assert dash.get("/api/ansible/ping").status_code == 200
    assert dash.post("/api/ansible/run", json={"playbook": "cloud_deploy.yml", "deploy_env": "green", "app_version": "3.0.0"}).status_code == 200
    assert dash.post("/api/terraform/plan", json={"env": "dev"}).status_code == 200

    # End-to-end automated pipeline across all 8 attached accounts
    auto = dash.post("/api/connections/automate", json={"deploy_env": "green", "app_version": "3.0.0"})
    assert auto.status_code == 200
    auto_json = auto.get_json()
    assert len(auto_json["steps"]) == 8
    assert auto_json["passed"] == 8
    assert auto_json["failed"] == 0
    assert auto_json["skipped"] == 0

    # Disconnect Jenkins and verify fail-closed 412 returns immediately
    disc = dash.delete("/api/connections/jenkins")
    assert disc.status_code == 200
    assert disc.get_json()["connected"] is False
    assert dash.get("/api/jenkins/jobs").status_code == 412

    # Partial automated pipeline after Jenkins disconnect marks Jenkins step SKIPPED_DISCONNECTED
    auto_partial = dash.post("/api/connections/automate", json={"deploy_env": "green", "app_version": "3.0.1"})
    assert auto_partial.status_code == 200
    ap_json = auto_partial.get_json()
    assert ap_json["skipped"] == 1
    assert any(s["tool"] == "jenkins" and s["status"] == "SKIPPED_DISCONNECTED" for s in ap_json["steps"])


def test_standalone_blue_green_shell_renders_without_forkline(tmp_path):
    _, dash = _make_isolated_platform(tmp_path)
    res = dash.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert "Blue-Green Release Platform" in html
    assert "view-toolchain" in html
