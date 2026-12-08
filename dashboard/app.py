"""
Blue-Green Release Platform — Standalone Control Plane & Canary Router.

Runs two clean Flask apps:
  - Control Plane UI & REST API on Port 8090 (configurable via DASHBOARD_PORT)
  - Live Weighted Canary / Cutover Router on Port 8095 (configurable via ROUTER_PORT)

If Blue (:8001) or Green (:8002) nodes are not already running on the host,
embedded isolated Flask cluster threads are started automatically so this
sub-project operates completely standalone or attached to devops_stack.py.
"""

import os
import sys
import threading
import time
import urllib.error
import urllib.request
from flask import Flask, Response, jsonify, render_template, request
import requests

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from dashboard.api.engine import ReleaseEngine


def create_router_app(engine: ReleaseEngine) -> Flask:
    """Create the live weighted Blue-Green reverse proxy router Flask app."""
    router = Flask("blue_green_router")

    @router.route("/", defaults={"subpath": ""}, methods=["GET", "POST", "PUT", "DELETE", "HEAD"])
    @router.route("/<path:subpath>", methods=["GET", "POST", "PUT", "DELETE", "HEAD"])
    def proxy_traffic(subpath):
        target, meta = engine.choose_upstream()
        req_path = f"/{subpath}" if subpath else "/"
        if request.query_string:
            req_path = f"{req_path}?{request.query_string.decode('utf-8', 'ignore')}"

        json_body = request.get_json(silent=True) if request.method in ("POST", "PUT") else None
        try:
            code, headers, body, dt_ms = engine._node_request(target, request.method, req_path, json_body=json_body, timeout=4.0)
            engine.record_routed_hit(target, code)
            resp = Response(body, status=code)
            content_type = headers.get("Content-Type") or headers.get("content-type")
            if content_type:
                resp.headers["Content-Type"] = content_type
            resp.headers["X-Release-Target"] = target
            resp.headers["X-Blue-Weight"] = str(meta["blue_weight"])
            resp.headers["X-Green-Weight"] = str(meta["green_weight"])
            resp.headers["X-Proxy-Latency-Ms"] = str(dt_ms)
            return resp
        except Exception as exc:
            engine.record_routed_hit(target, 502)
            return jsonify({"error": "Upstream cluster unreachable", "target": target, "detail": str(exc)}), 502

    return router


def create_dashboard_app(engine: ReleaseEngine | None = None) -> Flask:
    """Create the standalone Blue-Green Release Platform dashboard Flask app."""
    template_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    app = Flask(__name__, template_folder=template_dir, static_folder=static_dir)

    if engine is None:
        engine = ReleaseEngine(
            blue_url=os.environ.get("BLUE_URL", "http://127.0.0.1:8001"),
            green_url=os.environ.get("GREEN_URL", "http://127.0.0.1:8002"),
            router_port=int(os.environ.get("ROUTER_PORT", "8095")),
            gateway_url=os.environ.get("GATEWAY_URL", "http://127.0.0.1:8000"),
        )
    app.extensions["release_engine"] = engine

    @app.route("/")
    def home():
        return render_template(
            "index.html",
            dashboard_port=int(os.environ.get("DASHBOARD_PORT", "8090")),
            router_port=engine.router_port,
            blue_url=engine.blue_url,
            green_url=engine.green_url,
        )

    @app.route("/api/overview")
    def api_overview():
        return jsonify(engine.get_overview())

    @app.route("/api/split", methods=["POST"])
    def api_split():
        body = request.get_json(silent=True) or {}
        if "target" in body and "blue_weight" not in body:
            target = str(body["target"]).lower()
            blue_weight = 100 if target == "blue" else 0
        else:
            blue_weight = body.get("blue_weight", 100)
        reason = str(body.get("reason") or "Traffic split update from Release Console")
        force = bool(body.get("force", False))
        ok, payload = engine.set_traffic_split(blue_weight, reason=reason, force=force)
        return jsonify(payload), (200 if ok else 409)

    @app.route("/api/smoke-test", methods=["POST"])
    def api_smoke_test():
        body = request.get_json(silent=True) or {}
        target = str(body.get("target") or "green").lower()
        return jsonify(engine.run_smoke_tests(target))

    @app.route("/api/load-test", methods=["POST"])
    def api_load_test():
        body = request.get_json(silent=True) or {}
        count = body.get("count", 24)
        return jsonify(engine.run_load_burst(count=count))

    @app.route("/api/fault", methods=["POST"])
    def api_fault():
        body = request.get_json(silent=True) or {}
        target = str(body.get("target") or "blue").lower()
        action = str(body.get("action") or "fail").lower()
        latency_ms = int(body.get("latency_ms", 350))
        ok, payload = engine.trigger_fault(target, action, latency_ms=latency_ms)
        return jsonify(payload), (200 if ok else 400)

    @app.route("/api/deploy", methods=["POST"])
    def api_deploy():
        body = request.get_json(silent=True) or {}
        target = str(body.get("target") or "green").lower()
        version = str(body.get("version") or "2.1.0").strip()
        git_commit = str(body.get("git_commit") or "").strip()
        canary_pct = int(body.get("canary_pct", 25))
        auto_promote = bool(body.get("auto_promote", False))
        ok, payload = engine.stage_and_promote(
            target=target,
            version=version,
            git_commit=git_commit,
            canary_pct=canary_pct,
            auto_promote=auto_promote,
        )
        return jsonify(payload), (200 if ok else 409)

    @app.route("/api/rollback", methods=["POST"])
    def api_rollback():
        body = request.get_json(silent=True) or {}
        reason = str(body.get("reason") or "Operator emergency rollback")
        return jsonify(engine.emergency_rollback(reason=reason))

    @app.route("/api/circuit-breaker", methods=["POST"])
    def api_circuit_breaker():
        body = request.get_json(silent=True) or {}
        enabled = bool(body.get("enabled", True))
        return jsonify(engine.set_auto_rollback(enabled))

    @app.route("/api/history")
    def api_history():
        event_type = request.args.get("event_type", "ALL")
        limit = min(200, max(1, int(request.args.get("limit", "40"))))
        return jsonify({"events": engine.get_history(limit=limit, event_type=event_type)})

    @app.route("/api/history/export")
    def api_history_export():
        import json as _json
        payload = _json.dumps(engine.get_history(limit=200), indent=2)
        return Response(
            payload,
            status=200,
            mimetype="application/json",
            headers={"Content-Disposition": "attachment; filename=release_audit_history.json"},
        )

    @app.route("/api/history", methods=["DELETE"])
    def api_history_clear():
        return jsonify(engine.clear_history())

    @app.route("/api/progressive-rollout", methods=["POST"])
    def api_progressive_rollout():
        body = request.get_json(silent=True) or {}
        target = str(body.get("target") or "green").lower()
        version = str(body.get("version") or "2.2.0").strip()
        git_commit = str(body.get("git_commit") or "").strip()
        step_delay = float(body.get("step_delay_s", 1.5))
        if body.get("sync"):
            ok, payload = engine.run_progressive_rollout_sync(
                target=target, version=version, git_commit=git_commit, step_delay_s=step_delay
            )
            return jsonify(payload), (200 if ok else 409)
        ok, payload = engine.start_progressive_rollout(
            target=target, version=version, git_commit=git_commit, step_delay_s=step_delay
        )
        return jsonify(payload), (202 if ok else 409)

    @app.route("/api/rollout-status")
    def api_rollout_status():
        return jsonify(engine.get_rollout_status())

    @app.route("/api/metrics-raw")
    def api_metrics_raw():
        target = request.args.get("target", "blue").lower()
        return jsonify(engine.get_prometheus_metrics(target))

    @app.route("/api/nginx")
    def api_nginx():
        return jsonify(engine.get_nginx_status())

    @app.route("/api/nginx/sync", methods=["POST"])
    def api_nginx_sync():
        body = request.get_json(silent=True) or {}
        target = str(body.get("target") or ("blue" if engine._blue_weight >= engine._green_weight else "green")).lower()
        if target not in ("blue", "green"):
            return jsonify({"error": "target must be blue or green"}), 400
        engine._sync_nginx_and_gateway(target)
        engine.log_event("NGINX_SYNC", target, "SUCCESS", f"Synchronized Nginx upstream-active.conf -> {target}:8000.")
        return jsonify(engine.get_nginx_status())

    @app.route("/api/health")
    def api_health():
        diag = engine.get_backend_diagnostics()
        return jsonify(diag), (200 if diag["db_healthy"] else 503)

    # Terraform IaC routes (real CLI + connected AWS creds)
    @app.route("/api/terraform/info")
    def api_terraform_info():
        env = request.args.get("env", "dev")
        return jsonify(engine.terraform_info(env))

    @app.route("/api/terraform/outputs")
    def api_terraform_outputs():
        env = request.args.get("env", "dev")
        ok, payload = engine.terraform_outputs(env)
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify({"success": ok, **payload}), code

    @app.route("/api/terraform/resources")
    def api_terraform_resources():
        env = request.args.get("env", "dev")
        return jsonify(engine.terraform_resources(env))

    @app.route("/api/terraform/validate")
    def api_terraform_validate():
        env = request.args.get("env", "dev")
        ok, payload = engine.terraform_validate(env)
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/terraform/plan", methods=["POST"])
    def api_terraform_plan():
        body = request.get_json(silent=True) or {}
        env = str(body.get("env") or "dev")
        ok, payload = engine.terraform_plan(env)
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/terraform/apply", methods=["POST"])
    def api_terraform_apply():
        body = request.get_json(silent=True) or {}
        env = str(body.get("env") or "dev")
        confirm_apply = bool(body.get("confirm_apply", False))
        ok, payload = engine.terraform_apply(env, confirm_apply=confirm_apply)
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    # Ansible automation routes (real Docker/WSL/CLI execution)
    @app.route("/api/ansible/overview")
    def api_ansible_overview():
        return jsonify(engine.ansible_overview())

    @app.route("/api/ansible/playbook")
    def api_ansible_playbook():
        name = request.args.get("name", "cloud_deploy.yml")
        ok, payload = engine.ansible_playbook(name)
        return jsonify(payload), (200 if ok else 404)

    @app.route("/api/ansible/ping", methods=["GET", "POST"])
    def api_ansible_ping():
        ok, payload = engine.ansible_ping()
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/ansible/run", methods=["POST"])
    def api_ansible_run():
        body = request.get_json(silent=True) or {}
        playbook = str(body.get("playbook") or "cloud_deploy.yml")
        deploy_env = str(body.get("deploy_env") or "blue")
        app_version = str(body.get("app_version") or "").strip()
        hosts_override = str(body.get("hosts") or "").strip()
        sync_traffic = bool(body.get("sync_traffic", True))
        ok, payload = engine.ansible_run(
            playbook=playbook,
            deploy_env=deploy_env,
            app_version=app_version,
            hosts_override=hosts_override,
            sync_traffic=sync_traffic,
        )
        code = 412 if payload.get("connected") is False else (200 if ok else 409)
        return jsonify(payload), code

    # Real Tool Connections & Automation Hub routes
    @app.route("/api/connections")
    def api_connections_list():
        return jsonify(engine.connections_list())

    @app.route("/api/connections/<tool>/connect", methods=["POST"])
    def api_connections_connect(tool):
        body = request.get_json(silent=True) or {}
        ok, payload = engine.connections_connect(tool, body)
        return jsonify(payload), (200 if ok else 400)

    @app.route("/api/connections/<tool>", methods=["DELETE"])
    def api_connections_disconnect(tool):
        try:
            return jsonify(engine.connections_disconnect(tool))
        except ValueError as e:
            return jsonify({"error": str(e)}), 404

    @app.route("/api/connections/automate", methods=["POST"])
    def api_connections_automate():
        body = request.get_json(silent=True) or {}
        deploy_env = str(body.get("deploy_env") or "green")
        app_version = str(body.get("app_version") or "2.0.0")
        return jsonify(engine.connections_automate(deploy_env=deploy_env, app_version=app_version))

    # Real AWS, Docker, Jenkins, Prometheus, Grafana, Nagios endpoints
    @app.route("/api/aws/overview")
    def api_aws_overview():
        ok, payload = engine.aws_overview()
        return jsonify(payload), (200 if ok else 412)

    @app.route("/api/aws/ecr-login", methods=["POST"])
    def api_aws_ecr_login():
        ok, payload = engine.aws_ecr_login()
        return jsonify(payload), (200 if ok else 412)

    @app.route("/api/docker/containers")
    def api_docker_containers():
        return jsonify(engine.docker_status())

    @app.route("/api/docker/action", methods=["POST"])
    def api_docker_action():
        body = request.get_json(silent=True) or {}
        ok, payload = engine.docker_action(str(body.get("container") or ""), str(body.get("action") or ""))
        return jsonify(payload), (200 if ok else 400)

    @app.route("/api/docker/compose", methods=["POST"])
    def api_docker_compose():
        body = request.get_json(silent=True) or {}
        ok, payload = engine.docker_compose(str(body.get("action") or "up"), body.get("services"))
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/docker/logs")
    def api_docker_logs():
        cname = request.args.get("container", "")
        tail = int(request.args.get("tail", "80"))
        ok, payload = engine.docker_logs(cname, tail)
        return jsonify(payload), (200 if ok else 400)

    @app.route("/api/docker/build", methods=["POST"])
    def api_docker_build():
        body = request.get_json(silent=True) or {}
        ok, payload = engine.docker_build(str(body.get("dockerfile") or "docker/Dockerfile.green"), str(body.get("tag") or "cloud-release-platform:2.0.0"))
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/docker/files")
    def api_docker_files():
        return jsonify(engine.docker_files())

    @app.route("/api/docker/start-desktop", methods=["POST"])
    def api_docker_start_desktop():
        ok, payload = engine.docker_start_desktop()
        return jsonify(payload), (200 if ok else 400)

    @app.route("/api/jenkins/jobs")
    def api_jenkins_jobs():
        ok, payload = engine.jenkins_jobs()
        return jsonify(payload), (200 if ok else 412)

    @app.route("/api/jenkins/provision", methods=["POST"])
    def api_jenkins_provision():
        body = request.get_json(silent=True) or {}
        ok, payload = engine.jenkins_provision(str(body.get("job") or "blue-green-deployment"))
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/jenkins/build", methods=["POST"])
    def api_jenkins_build():
        body = request.get_json(silent=True) or {}
        ok, payload = engine.jenkins_trigger(str(body.get("job") or "blue-green-deployment"))
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/jenkins/details")
    def api_jenkins_details():
        job = request.args.get("job", "blue-green-deployment")
        ok, payload = engine.jenkins_details(job)
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/prometheus/query")
    def api_prom_query():
        q = request.args.get("query", "up")
        ok, payload = engine.prometheus_query(q)
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/prometheus/targets")
    def api_prom_targets():
        ok, payload = engine.prometheus_targets()
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/grafana/overview")
    def api_grafana_overview():
        ok, payload = engine.grafana_overview()
        return jsonify(payload), (200 if ok else 412)

    @app.route("/api/grafana/provision", methods=["POST"])
    def api_grafana_provision():
        ok, payload = engine.grafana_provision()
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    @app.route("/api/nagios/status")
    def api_nagios_status():
        ok, payload = engine.nagios_status()
        return jsonify(payload), (200 if ok else 412)

    @app.route("/api/nagios/recheck", methods=["POST"])
    def api_nagios_recheck():
        body = request.get_json(silent=True) or {}
        ok, payload = engine.nagios_recheck(str(body.get("host") or "app-blue"))
        code = 412 if payload.get("connected") is False else (200 if ok else 400)
        return jsonify(payload), code

    # Live preview endpoint routed right through the engine on the same origin
    @app.route("/live", defaults={"subpath": ""}, methods=["GET"])
    @app.route("/live/<path:subpath>", methods=["GET"])
    def live_preview(subpath):
        target, meta = engine.choose_upstream()
        req_path = f"/{subpath}" if subpath else "/"
        try:
            code, headers, body, dt_ms = engine._node_request(target, "GET", req_path, timeout=4.0)
            engine.record_routed_hit(target, code)
            resp = Response(body, status=code)
            ct = headers.get("Content-Type") or headers.get("content-type")
            if ct:
                resp.headers["Content-Type"] = ct
            resp.headers["X-Release-Target"] = target
            resp.headers["X-Proxy-Latency-Ms"] = str(dt_ms)
            return resp
        except Exception as exc:
            return jsonify({"error": str(exc), "target": target}), 502

    return app


def _is_port_live(url: str) -> bool:
    try:
        r = requests.get(f"{url}/health", timeout=0.8)
        return r.status_code in (200, 503)
    except Exception:
        return False


def _ensure_clusters_running(blue_url: str, green_url: str):
    """Launch embedded Blue/Green Flask nodes only if external ports are offline."""
    from werkzeug.serving import run_simple
    from app.app import create_app

    if not _is_port_live(blue_url):
        blue_port = int(blue_url.rsplit(":", 1)[-1])
        blue_app = create_app(env_name="blue", version_str="1.0.0", port=blue_port)
        threading.Thread(
            target=lambda: run_simple("0.0.0.0", blue_port, blue_app, threaded=True, use_reloader=False),
            name="embedded-blue",
            daemon=True,
        ).start()
        print(f"[RELEASE-PLATFORM] Embedded BLUE cluster started on http://127.0.0.1:{blue_port}")

    if not _is_port_live(green_url):
        green_port = int(green_url.rsplit(":", 1)[-1])
        green_app = create_app(env_name="green", version_str="2.0.0", port=green_port)
        threading.Thread(
            target=lambda: run_simple("0.0.0.0", green_port, green_app, threaded=True, use_reloader=False),
            name="embedded-green",
            daemon=True,
        ).start()
        print(f"[RELEASE-PLATFORM] Embedded GREEN cluster started on http://127.0.0.1:{green_port}")


def run_standalone():
    dashboard_port = int(os.environ.get("DASHBOARD_PORT", "8090"))
    router_port = int(os.environ.get("ROUTER_PORT", "8095"))
    blue_url = os.environ.get("BLUE_URL", "http://127.0.0.1:8001")
    green_url = os.environ.get("GREEN_URL", "http://127.0.0.1:8002")

    _ensure_clusters_running(blue_url, green_url)

    engine = ReleaseEngine(
        blue_url=blue_url,
        green_url=green_url,
        router_port=router_port,
        gateway_url=os.environ.get("GATEWAY_URL", "http://127.0.0.1:8000"),
    )
    dash_app = create_dashboard_app(engine)
    router_app = create_router_app(engine)

    from werkzeug.serving import run_simple

    def _watchdog():
        time.sleep(3)
        while True:
            try:
                engine.evaluate_watchdog_tick()
            except Exception:
                pass
            time.sleep(2.5)

    threading.Thread(target=_watchdog, name="release-circuit-breaker", daemon=True).start()
    threading.Thread(
        target=lambda: run_simple("0.0.0.0", router_port, router_app, threaded=True, use_reloader=False),
        name="canary-router",
        daemon=True,
    ).start()
    print(f"[RELEASE-PLATFORM] Weighted Traffic Router active -> http://localhost:{router_port}/")
    print(f"[RELEASE-PLATFORM] Liquid Glass Console active  -> http://localhost:{dashboard_port}/")
    run_simple("0.0.0.0", dashboard_port, dash_app, threaded=True, use_reloader=False)


if __name__ == "__main__":
    run_standalone()
