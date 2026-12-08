"""
Cloud Release Platform — Main Flask Application.

Provides isolated Blue/Green environment runtimes, health checks,
version info, Prometheus metrics, failure/latency simulation, live
release staging, and a Liquid Glass Blue-Green node UI.
"""

from collections import deque
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone

from flask import Flask, jsonify, render_template, request
from prometheus_client import (
    REGISTRY,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    CONTENT_TYPE_LATEST,
)

try:
    # When running as a package (e.g., via gunicorn app.wsgi:app)
    from app.config import AppConfig
except ImportError:
    # When running standalone (python app.py)
    from config import AppConfig

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=getattr(logging, AppConfig.LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("cloud-release-platform")


# ---------------------------------------------------------------------------
# Prometheus metrics
# ---------------------------------------------------------------------------
def _get_or_create_metric(collector_cls, name, documentation, *args, **kwargs):
    if name in REGISTRY._names_to_collectors:
        return REGISTRY._names_to_collectors[name]
    return collector_cls(name, documentation, *args, **kwargs)


REQUEST_COUNT = _get_or_create_metric(
    Counter,
    "http_requests_total",
    "Total HTTP requests",
    ["method", "endpoint", "status"],
)
REQUEST_DURATION = _get_or_create_metric(
    Histogram,
    "http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "endpoint"],
)
APP_INFO = _get_or_create_metric(
    Gauge,
    "app_info",
    "Application metadata",
    ["version", "environment"],
)
APP_UP = _get_or_create_metric(
    Gauge,
    "app_up",
    "Whether the application is up (1) or in failure mode (0)",
)
ENV_UP = _get_or_create_metric(
    Gauge,
    "cluster_environment_up",
    "Whether a specific environment node is up (1) or degraded (0)",
    ["environment", "version"],
)
ENV_LATENCY = _get_or_create_metric(
    Gauge,
    "cluster_injected_latency_ms",
    "Injected synthetic latency per environment in milliseconds",
    ["environment"],
)

# Backward-compatible module-level reference (kept for legacy unit test setup)
_failure_mode: bool = False


def create_app(
    env_name: str | None = None,
    version_str: str | None = None,
    git_commit: str | None = None,
    port: int | None = None,
    control_plane_url: str | None = None,
) -> Flask:
    """Application factory creating an isolated Blue or Green node instance."""
    cfg = AppConfig.load_runtime(
        env_name=env_name,
        version_str=version_str,
        git_commit=git_commit,
        port=port,
    )

    template_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    app = Flask(__name__, template_folder=template_dir, static_folder=static_dir)
    app.config["APP_VERSION"] = cfg["app_version"]
    app.config["APP_ENV"] = cfg["app_env"]
    app.config["PORT"] = cfg["port"]

    lock = threading.Lock()
    state = {
        "start_time": time.time(),
        "failure_mode": False,
        "injected_latency_ms": 0,
        "requests_total": 0,
        "errors_total": 0,
        "latencies_ms": deque(maxlen=200),
        "recent_requests": deque(maxlen=30),
        "config": cfg,
        "control_plane_url": control_plane_url or os.environ.get("RELEASE_DASHBOARD_URL", "http://127.0.0.1:8090"),
    }
    app.extensions["release_state"] = state
    app.extensions["release_lock"] = lock

    APP_INFO.labels(version=cfg["app_version"], environment=cfg["app_env"]).set(1)
    APP_UP.set(1)
    ENV_UP.labels(environment=cfg["app_env"], version=cfg["app_version"]).set(1)
    ENV_LATENCY.labels(environment=cfg["app_env"]).set(0)

    def _compute_latency_stats() -> tuple[float, float]:
        samples = list(state["latencies_ms"])
        if not samples:
            return 0.0, 0.0
        avg_ms = sum(samples) / len(samples)
        ordered = sorted(samples)
        p95_idx = min(len(ordered) - 1, max(0, int(len(ordered) * 0.95)))
        return round(avg_ms, 2), round(ordered[p95_idx], 2)

    @app.before_request
    def _start_timer():
        request._start_time = time.time()  # type: ignore[attr-defined]
        if request.path in ("/", "/health", "/api/status", "/version"):
            delay_ms = state["injected_latency_ms"]
            if delay_ms > 0:
                time.sleep(min(delay_ms, 5000) / 1000.0)

    @app.after_request
    def _record_metrics(response):
        # Avoid tracking /metrics itself to prevent feedback loops
        if request.path == "/metrics":
            return response

        elapsed = time.time() - getattr(request, "_start_time", time.time())
        elapsed_ms = round(elapsed * 1000.0, 2)
        endpoint = request.path

        REQUEST_COUNT.labels(
            method=request.method,
            endpoint=endpoint,
            status=response.status_code,
        ).inc()
        REQUEST_DURATION.labels(
            method=request.method,
            endpoint=endpoint,
        ).observe(elapsed)

        with lock:
            state["requests_total"] += 1
            if response.status_code >= 500:
                state["errors_total"] += 1
            state["latencies_ms"].append(elapsed_ms)
            state["recent_requests"].appendleft(
                {
                    "time": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                    "method": request.method,
                    "path": endpoint,
                    "status": response.status_code,
                    "duration_ms": elapsed_ms,
                }
            )

        response.headers["X-Release-Env"] = state["config"]["app_env"]
        response.headers["X-Release-Version"] = state["config"]["app_version"]

        logger.info(
            "env=%s method=%s path=%s status=%s duration=%.4fs",
            state["config"]["app_env"],
            request.method,
            request.path,
            response.status_code,
            elapsed,
        )
        return response

    @app.route("/")
    def index():
        """Render the Liquid Glass node dashboard."""
        with lock:
            node_cfg = dict(state["config"])
            is_failing = state["failure_mode"]
        return render_template(
            "index.html",
            app_name="Cloud Release Platform",
            version=node_cfg["app_version"],
            environment=node_cfg["app_env"],
            git_commit=node_cfg["git_commit"],
            port=node_cfg["port"],
            deployment_timestamp=node_cfg["deployment_timestamp"],
            failure_mode=is_failing,
            control_plane_url=state["control_plane_url"],
        )

    @app.route("/health")
    def health():
        """Health-check endpoint. Returns 503 when in failure mode."""
        with lock:
            is_failing = state["failure_mode"]
            node_cfg = dict(state["config"])
            uptime = round(time.time() - state["start_time"], 2)
            latency_ms = state["injected_latency_ms"]

        status = "unhealthy" if is_failing else "healthy"
        code = 503 if is_failing else 200
        payload = {
            "status": status,
            "environment": node_cfg["app_env"],
            "version": node_cfg["app_version"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "uptime_seconds": uptime,
            "latency_injected_ms": latency_ms,
        }
        return jsonify(payload), code

    @app.route("/version")
    def version():
        """Return version metadata."""
        with lock:
            node_cfg = dict(state["config"])
        return jsonify(
            {
                "version": node_cfg["app_version"],
                "git_commit": node_cfg["git_commit"],
                "build_date": node_cfg["deployment_timestamp"],
                "environment": node_cfg["app_env"],
            }
        )

    @app.route("/metrics")
    def metrics():
        """Prometheus-compatible metrics endpoint."""
        return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}

    @app.route("/simulate-failure", methods=["POST"])
    def simulate_failure():
        """Put this environment node into failure mode."""
        global _failure_mode
        _failure_mode = True
        with lock:
            state["failure_mode"] = True
            env_key = state["config"]["app_env"]
            ver_key = state["config"]["app_version"]
        APP_UP.set(0)
        ENV_UP.labels(environment=env_key, version=ver_key).set(0)
        logger.warning("Failure mode ACTIVATED for env=%s", env_key)
        return jsonify(
            {
                "message": f"Failure mode activated on {env_key.upper()}",
                "failure_mode": True,
                "environment": env_key,
            }
        )

    @app.route("/simulate-recovery", methods=["POST"])
    def simulate_recovery():
        """Recover this environment node from failure mode."""
        global _failure_mode
        _failure_mode = False
        with lock:
            state["failure_mode"] = False
            state["injected_latency_ms"] = 0
            env_key = state["config"]["app_env"]
            ver_key = state["config"]["app_version"]
        APP_UP.set(1)
        ENV_UP.labels(environment=env_key, version=ver_key).set(1)
        ENV_LATENCY.labels(environment=env_key).set(0)
        logger.info("Failure mode DEACTIVATED — recovered env=%s", env_key)
        return jsonify(
            {
                "message": f"Recovery complete on {env_key.upper()}",
                "failure_mode": False,
                "environment": env_key,
            }
        )

    @app.route("/api/latency", methods=["POST"])
    def set_latency():
        """Inject or clear synthetic latency (0-5000ms) for canary/SLO testing."""
        body = request.get_json(silent=True) or {}
        try:
            latency_ms = max(0, min(5000, int(body.get("latency_ms", 0))))
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid latency_ms integer"}), 400
        with lock:
            state["injected_latency_ms"] = latency_ms
            env_key = state["config"]["app_env"]
        ENV_LATENCY.labels(environment=env_key).set(latency_ms)
        return jsonify(
            {
                "environment": env_key,
                "injected_latency_ms": latency_ms,
                "message": f"Synthetic latency set to {latency_ms}ms on {env_key.upper()}",
            }
        )

    @app.route("/api/stage-release", methods=["POST"])
    def stage_release():
        """Stage a new release version / commit on this environment node."""
        body = request.get_json(silent=True) or {}
        new_version = str(body.get("version") or "").strip()
        new_commit = str(body.get("git_commit") or "").strip()
        with lock:
            old_ver = state["config"]["app_version"]
            env_key = state["config"]["app_env"]
            if new_version:
                state["config"]["app_version"] = new_version
                app.config["APP_VERSION"] = new_version
            if new_commit:
                state["config"]["git_commit"] = new_commit
            state["config"]["deployment_timestamp"] = datetime.now(timezone.utc).isoformat()
            updated = dict(state["config"])
        ENV_UP.labels(environment=env_key, version=updated["app_version"]).set(0 if state["failure_mode"] else 1)
        APP_INFO.labels(version=updated["app_version"], environment=env_key).set(1)
        logger.info("Staged release env=%s %s -> %s", env_key, old_ver, updated["app_version"])
        return jsonify(
            {
                "environment": env_key,
                "previous_version": old_ver,
                "version": updated["app_version"],
                "git_commit": updated["git_commit"],
                "deployment_timestamp": updated["deployment_timestamp"],
            }
        )

    @app.route("/api/reset", methods=["POST"])
    def reset_telemetry():
        """Reset per-node telemetry counters and failure/latency flags."""
        global _failure_mode
        _failure_mode = False
        with lock:
            state["failure_mode"] = False
            state["injected_latency_ms"] = 0
            state["requests_total"] = 0
            state["errors_total"] = 0
            state["latencies_ms"].clear()
            state["recent_requests"].clear()
            env_key = state["config"]["app_env"]
            ver_key = state["config"]["app_version"]
        APP_UP.set(1)
        ENV_UP.labels(environment=env_key, version=ver_key).set(1)
        ENV_LATENCY.labels(environment=env_key).set(0)
        return jsonify({"message": f"Telemetry reset on {env_key.upper()}", "environment": env_key})

    @app.route("/api/status")
    def api_status():
        """Full status JSON combining health, version, config, and live telemetry."""
        with lock:
            node_cfg = dict(state["config"])
            is_failing = state["failure_mode"]
            req_total = state["requests_total"]
            err_total = state["errors_total"]
            avg_ms, p95_ms = _compute_latency_stats()
            recent = list(state["recent_requests"])[:10]
            latency_injected = state["injected_latency_ms"]
            uptime = round(time.time() - state["start_time"], 2)

        error_rate = round((err_total / req_total) * 100.0, 2) if req_total else 0.0
        return jsonify(
            {
                "app_name": "Cloud Release Platform",
                "version": node_cfg["app_version"],
                "environment": node_cfg["app_env"],
                "git_commit": node_cfg["git_commit"],
                "deployment_timestamp": node_cfg["deployment_timestamp"],
                "uptime_seconds": uptime,
                "failure_mode": is_failing,
                "status": "unhealthy" if is_failing else "healthy",
                "injected_latency_ms": latency_injected,
                "requests_total": req_total,
                "errors_total": err_total,
                "error_rate_pct": error_rate,
                "avg_latency_ms": avg_ms,
                "p95_latency_ms": p95_ms,
                "recent_requests": recent,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )

    return app


# ---------------------------------------------------------------------------
# Standalone execution
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    application = create_app()
    application.run(
        host="0.0.0.0",
        port=application.config["PORT"],
        debug=AppConfig.DEBUG,
    )
