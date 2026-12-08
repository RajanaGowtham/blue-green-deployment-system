"""
Blue-Green Release Platform — Orchestration Engine & State Store.

Handles live cluster telemetry probing, weighted Canary traffic routing,
zero-downtime cutovers, automated smoke verification, load bursts,
version staging, fault injection, and autonomous circuit-breaker rollback.
"""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
import random
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
import requests

import docker_manager
from dashboard.api import infra_tools
from real_integrations import ConnectionVault


class ReleaseEngine:
    """Core orchestration state machine for the Blue-Green Release Platform."""

    def __init__(
        self,
        blue_url: str = "http://127.0.0.1:8001",
        green_url: str = "http://127.0.0.1:8002",
        router_port: int = 8095,
        gateway_url: str = "http://127.0.0.1:8000",
        base_dir: str | None = None,
        infra_dir: str | None = None,
        db_path: str | None = None,
        vault_db_path: str | None = None,
        vault_key_path: str | None = None,
        blue_client=None,
        green_client=None,
    ):
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.base_dir = base_dir or repo_root
        self.infra_dir = infra_dir or repo_root
        self.db_path = db_path or os.path.join(self.base_dir, "dashboard", "release_history.db")
        self.vault = ConnectionVault(
            base_dir=self.infra_dir,
            db_path=vault_db_path or os.path.join(self.base_dir, "platform_connections.db"),
            key_path=vault_key_path or os.path.join(self.base_dir, ".vault.key"),
        )
        self.blue_url = blue_url.rstrip("/")
        self.green_url = green_url.rstrip("/")
        self.router_port = int(router_port)
        self.gateway_url = gateway_url.rstrip("/")
        # Optional WSGI test clients for in-process integration/e2e testing
        self._clients = {"blue": blue_client, "green": green_client}

        self._lock = threading.Lock()
        self._blue_weight = 100
        self._green_weight = 0
        self._auto_rollback = True
        self._consecutive_unhealthy = {"blue": 0, "green": 0}
        self._last_smoke: dict | None = None
        self._last_load: dict | None = None
        self._telemetry_history: deque[dict] = deque(maxlen=40)
        self._routed_hits = {"blue": 0, "green": 0, "errors": 0}
        self._rollout_state: dict = {
            "active": False,
            "target": "green",
            "version": "",
            "phase": "idle",
            "steps": [],
            "result": None,
            "started_at": None,
            "finished_at": None,
        }

        self._init_db()
        self._load_persisted_state()

    # ------------------------------------------------------------------
    # SQLite persistence
    # ------------------------------------------------------------------
    def _init_db(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS router_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    blue_weight INTEGER NOT NULL DEFAULT 100,
                    green_weight INTEGER NOT NULL DEFAULT 0,
                    auto_rollback INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS release_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    target TEXT NOT NULL,
                    blue_weight INTEGER NOT NULL,
                    green_weight INTEGER NOT NULL,
                    version TEXT,
                    status TEXT NOT NULL,
                    latency_ms REAL,
                    message TEXT NOT NULL
                )
                """
            )
            row = conn.execute("SELECT id FROM router_state WHERE id = 1").fetchone()
            if not row:
                now = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    "INSERT INTO router_state (id, blue_weight, green_weight, auto_rollback, updated_at) VALUES (1, 100, 0, 1, ?)",
                    (now,),
                )
                conn.execute(
                    """
                    INSERT INTO release_events (created_at, event_type, target, blue_weight, green_weight, version, status, latency_ms, message)
                    VALUES (?, 'SYSTEM_INIT', 'blue', 100, 0, '1.0.0', 'SUCCESS', 0.0, 'Blue-Green Release Platform initialized with 100% traffic on BLUE.')
                    """,
                    (now,),
                )
            conn.commit()
        finally:
            conn.close()

    def _load_persisted_state(self):
        conn = sqlite3.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT blue_weight, green_weight, auto_rollback FROM router_state WHERE id = 1"
            ).fetchone()
            if row:
                self._blue_weight = int(row[0])
                self._green_weight = int(row[1])
                self._auto_rollback = bool(row[2])
        finally:
            conn.close()

    def _save_router_state(self):
        now = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "UPDATE router_state SET blue_weight = ?, green_weight = ?, auto_rollback = ?, updated_at = ? WHERE id = 1",
                (self._blue_weight, self._green_weight, int(self._auto_rollback), now),
            )
            conn.commit()
        finally:
            conn.close()

    def log_event(
        self,
        event_type: str,
        target: str,
        status: str,
        message: str,
        version: str = "",
        latency_ms: float = 0.0,
    ) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            bw = self._blue_weight
            gw = self._green_weight
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                """
                INSERT INTO release_events (created_at, event_type, target, blue_weight, green_weight, version, status, latency_ms, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (now, event_type, target, bw, gw, version, status, round(latency_ms, 2), message),
            )
            conn.commit()
        finally:
            conn.close()
        return {
            "created_at": now,
            "event_type": event_type,
            "target": target,
            "blue_weight": bw,
            "green_weight": gw,
            "version": version,
            "status": status,
            "latency_ms": round(latency_ms, 2),
            "message": message,
        }

    def get_history(self, limit: int = 30, event_type: str | None = None) -> list[dict]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            if event_type and event_type.upper() != "ALL":
                rows = conn.execute(
                    "SELECT * FROM release_events WHERE event_type = ? ORDER BY id DESC LIMIT ?",
                    (event_type.upper(), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM release_events ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def clear_history(self) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            bw, gw = self._blue_weight, self._green_weight
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("DELETE FROM release_events")
            conn.execute(
                """
                INSERT INTO release_events (created_at, event_type, target, blue_weight, green_weight, version, status, latency_ms, message)
                VALUES (?, 'AUDIT_RESET', 'system', ?, ?, '', 'SUCCESS', 0.0, 'Audit timeline cleared by operator.')
                """,
                (now, bw, gw),
            )
            conn.commit()
        finally:
            conn.close()
        return {"cleared": True, "timestamp": now}

    # ------------------------------------------------------------------
    # HTTP helper (supports both live sockets and Flask test clients)
    # ------------------------------------------------------------------
    def _node_request(self, target: str, method: str, path: str, json_body: dict | None = None, timeout: float = 3.0):
        client = self._clients.get(target)
        if client is not None:
            t0 = time.perf_counter()
            if method == "GET":
                resp = client.get(path)
            elif method == "POST":
                resp = client.post(path, json=json_body)
            elif method == "PUT":
                resp = client.put(path, json=json_body)
            else:
                resp = client.open(path, method=method)
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return resp.status_code, dict(resp.headers), resp.get_data(), dt_ms

        base_url = self.blue_url if target == "blue" else self.green_url
        url = f"{base_url}{path}"
        t0 = time.perf_counter()
        if method == "GET":
            r = requests.get(url, timeout=timeout)
        elif method == "POST":
            r = requests.post(url, json=json_body, timeout=timeout)
        elif method == "PUT":
            r = requests.put(url, json=json_body, timeout=timeout)
        else:
            r = requests.request(method, url, json=json_body, timeout=timeout)
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return r.status_code, dict(r.headers), r.content, dt_ms

    # ------------------------------------------------------------------
    # Cluster Telemetry Probing
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_prometheus_total(metrics_text: str) -> int:
        total = 0.0
        for line in metrics_text.splitlines():
            if line.startswith("http_requests_total{"):
                match = re.search(r"\}\s+([\d.eE+-]+)$", line.strip())
                if match:
                    try:
                        total += float(match.group(1))
                    except ValueError:
                        pass
        return int(total)

    def probe_node(self, target: str) -> dict:
        base_url = self.blue_url if target == "blue" else self.green_url
        try:
            code, _, raw, probe_ms = self._node_request(target, "GET", "/api/status", timeout=2.5)
            data = requests.models.Response()
            import json as _json
            payload = _json.loads(raw.decode("utf-8"))

            health_code, _, health_raw, health_ms = self._node_request(target, "GET", "/health", timeout=2.5)
            health_json = _json.loads(health_raw.decode("utf-8"))

            prom_code, _, prom_raw, _ = self._node_request(target, "GET", "/metrics", timeout=2.5)
            prom_reqs = self._parse_prometheus_total(prom_raw.decode("utf-8", "ignore")) if prom_code == 200 else 0

            is_healthy = health_code == 200 and health_json.get("status") == "healthy"
            return {
                "target": target,
                "url": base_url,
                "reachable": True,
                "healthy": is_healthy,
                "health_http_code": health_code,
                "status": "healthy" if is_healthy else "unhealthy",
                "environment": payload.get("environment", target),
                "version": payload.get("version", "unknown"),
                "git_commit": payload.get("git_commit", "unknown"),
                "deployment_timestamp": payload.get("deployment_timestamp", ""),
                "uptime_seconds": payload.get("uptime_seconds", 0.0),
                "failure_mode": bool(payload.get("failure_mode", not is_healthy)),
                "injected_latency_ms": payload.get("injected_latency_ms", 0),
                "requests_total": payload.get("requests_total", prom_reqs),
                "errors_total": payload.get("errors_total", 0),
                "error_rate_pct": payload.get("error_rate_pct", 0.0),
                "avg_latency_ms": payload.get("avg_latency_ms", probe_ms),
                "p95_latency_ms": payload.get("p95_latency_ms", probe_ms),
                "probe_latency_ms": health_ms,
                "recent_requests": payload.get("recent_requests", []),
                "prometheus_requests_total": prom_reqs,
            }
        except Exception as exc:
            return {
                "target": target,
                "url": base_url,
                "reachable": False,
                "healthy": False,
                "health_http_code": 502,
                "status": "unreachable",
                "environment": target,
                "version": "offline",
                "git_commit": "—",
                "deployment_timestamp": "",
                "uptime_seconds": 0,
                "failure_mode": True,
                "injected_latency_ms": 0,
                "requests_total": 0,
                "errors_total": 0,
                "error_rate_pct": 100.0,
                "avg_latency_ms": 0,
                "p95_latency_ms": 0,
                "probe_latency_ms": 0,
                "recent_requests": [],
                "error": str(exc),
            }

    def get_overview(self) -> dict:
        blue = self.probe_node("blue")
        green = self.probe_node("green")
        with self._lock:
            bw = self._blue_weight
            gw = self._green_weight
            auto_rb = self._auto_rollback
            routed = dict(self._routed_hits)
            last_smoke = self._last_smoke
            last_load = self._last_load

        if bw == 100:
            mode = "blue"
        elif gw == 100:
            mode = "green"
        else:
            mode = "canary"

        sample = {
            "time": datetime.now(timezone.utc).strftime("%H:%M:%S"),
            "blue_ms": blue["probe_latency_ms"],
            "green_ms": green["probe_latency_ms"],
            "blue_weight": bw,
            "green_weight": gw,
            "blue_healthy": 1 if blue["healthy"] else 0,
            "green_healthy": 1 if green["healthy"] else 0,
        }
        with self._lock:
            self._telemetry_history.append(sample)
            series = list(self._telemetry_history)

        return {
            "mode": mode,
            "blue_weight": bw,
            "green_weight": gw,
            "auto_rollback": auto_rb,
            "router_port": self.router_port,
            "routed_hits": routed,
            "blue": blue,
            "green": green,
            "series": series,
            "last_smoke": last_smoke,
            "last_load": last_load,
            "history": self.get_history(20),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    # ------------------------------------------------------------------
    # Traffic Routing & Cutover
    # ------------------------------------------------------------------
    def choose_upstream(self) -> tuple[str, dict]:
        """Select upstream environment ('blue' or 'green') using current weights."""
        with self._lock:
            bw = self._blue_weight
            gw = self._green_weight
        if bw >= 100:
            chosen = "blue"
        elif gw >= 100:
            chosen = "green"
        else:
            chosen = "blue" if random.randint(1, 100) <= bw else "green"
        meta = {"blue_weight": bw, "green_weight": gw, "mode": "canary" if 0 < bw < 100 else chosen}
        return chosen, meta

    def record_routed_hit(self, target: str, status_code: int):
        with self._lock:
            if target in self._routed_hits:
                self._routed_hits[target] += 1
            if status_code >= 500:
                self._routed_hits["errors"] += 1

    def _sync_nginx_and_gateway(self, target: str):
        """Sync Nginx upstream file and Forkline Gateway when 100% cutover happens."""
        if target not in ("blue", "green"):
            return
        nginx_conf = os.path.join(self.base_dir, "nginx", "upstream-active.conf")
        os.makedirs(os.path.dirname(nginx_conf), exist_ok=True)
        with open(nginx_conf, "w", encoding="utf-8") as f:
            f.write(f"# Active upstream promoted to {target.upper()}\nupstream active_app {{\n    server {target}:8000;\n}}\n")

        if self._clients["blue"] is None:
            try:
                subprocess.run(["docker", "exec", "nginx-proxy", "nginx", "-s", "reload"], capture_output=True, timeout=1.5)
            except Exception:
                pass
            try:
                requests.post(
                    f"{self.gateway_url}/api/gateway/switch",
                    json={"target": target, "repo": "blue-and-green"},
                    timeout=1.2,
                )
            except Exception:
                pass

    def set_traffic_split(self, blue_weight: int, reason: str = "Manual traffic shift", force: bool = False) -> tuple[bool, dict]:
        try:
            bw = max(0, min(100, int(blue_weight)))
        except (TypeError, ValueError):
            return False, {"error": "blue_weight must be an integer between 0 and 100."}
        gw = 100 - bw

        if not force:
            if bw > 0:
                blue = self.probe_node("blue")
                if not blue["healthy"]:
                    return False, {
                        "error": f"Blocked cutover: BLUE failed health check ({blue['status']}, HTTP {blue['health_http_code']}).",
                        "blocked_by": "blue",
                    }
            if gw > 0:
                green = self.probe_node("green")
                if not green["healthy"]:
                    return False, {
                        "error": f"Blocked cutover: GREEN failed health check ({green['status']}, HTTP {green['health_http_code']}).",
                        "blocked_by": "green",
                    }

        with self._lock:
            self._blue_weight = bw
            self._green_weight = gw
            self._consecutive_unhealthy = {"blue": 0, "green": 0}
        self._save_router_state()

        if bw == 100:
            self._sync_nginx_and_gateway("blue")
            ev_type = "CUTOVER_BLUE"
            target_label = "blue"
        elif gw == 100:
            self._sync_nginx_and_gateway("green")
            ev_type = "CUTOVER_GREEN"
            target_label = "green"
        else:
            ev_type = "CANARY_SPLIT"
            target_label = f"blue:{bw}%/green:{gw}%"

        event = self.log_event(ev_type, target_label, "SUCCESS", reason)
        return True, {
            "blue_weight": bw,
            "green_weight": gw,
            "mode": "canary" if 0 < bw < 100 else target_label,
            "event": event,
        }

    # ------------------------------------------------------------------
    # Automated Smoke Tests & Load Burst
    # ------------------------------------------------------------------
    def run_smoke_tests(self, target: str = "green") -> dict:
        if target not in ("blue", "green"):
            target = "green" if self._green_weight >= self._blue_weight else "blue"

        checks = []
        import json as _json
        specs = [
            ("Dashboard Render", "/", lambda c, _h, d: c == 200 and b"Cloud Release Platform" in d),
            ("Health Probe", "/health", lambda c, _h, d: c == 200 and _json.loads(d.decode()).get("status") == "healthy"),
            ("Version Metadata", "/version", lambda c, _h, d: c == 200 and all(k in _json.loads(d.decode()) for k in ("version", "environment", "git_commit"))),
            ("Prometheus Scrape", "/metrics", lambda c, _h, d: c == 200 and b"app_up" in d and b"http_requests_total" in d),
            ("Telemetry API", "/api/status", lambda c, _h, d: c == 200 and _json.loads(d.decode()).get("status") == "healthy"),
        ]

        all_ok = True
        total_ms = 0.0
        for label, path, validator in specs:
            try:
                code, _, data, dt_ms = self._node_request(target, "GET", path, timeout=3.0)
                ok = bool(validator(code, {}, data))
                total_ms += dt_ms
                checks.append(
                    {
                        "name": label,
                        "path": path,
                        "http_code": code,
                        "latency_ms": dt_ms,
                        "passed": ok,
                    }
                )
                if not ok:
                    all_ok = False
            except Exception as exc:
                all_ok = False
                checks.append(
                    {
                        "name": label,
                        "path": path,
                        "http_code": 0,
                        "latency_ms": 0.0,
                        "passed": False,
                        "error": str(exc),
                    }
                )

        summary = {
            "target": target,
            "passed": all_ok,
            "checks": checks,
            "total_latency_ms": round(total_ms, 2),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            self._last_smoke = summary
        self.log_event(
            "SMOKE_TEST",
            target,
            "PASSED" if all_ok else "FAILED",
            f"Smoke verification on {target.upper()} ({sum(1 for c in checks if c['passed'])}/{len(checks)} checks passed).",
            latency_ms=total_ms,
        )
        return summary

    def run_load_burst(self, count: int = 24) -> dict:
        count = max(1, min(100, int(count)))
        blue_hits = 0
        green_hits = 0
        ok_count = 0
        err_count = 0
        latencies = []

        def _hit(_idx: int):
            chosen, _ = self.choose_upstream()
            try:
                code, _, _, dt_ms = self._node_request(chosen, "GET", "/health", timeout=3.0)
                return chosen, code, dt_ms
            except Exception:
                return chosen, 502, 0.0

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(_hit, range(count)))

        for chosen, code, dt_ms in results:
            self.record_routed_hit(chosen, code)
            if chosen == "blue":
                blue_hits += 1
            else:
                green_hits += 1
            if 200 <= code < 400:
                ok_count += 1
            else:
                err_count += 1
            latencies.append(dt_ms)

        avg_ms = round(sum(latencies) / len(latencies), 2) if latencies else 0.0
        ordered = sorted(latencies)
        p95_ms = round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 2) if ordered else 0.0

        summary = {
            "requests": count,
            "blue_hits": blue_hits,
            "green_hits": green_hits,
            "success_2xx": ok_count,
            "error_5xx": err_count,
            "avg_latency_ms": avg_ms,
            "p95_latency_ms": p95_ms,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            self._last_load = summary
        self.log_event(
            "LOAD_BURST",
            f"blue:{blue_hits}/green:{green_hits}",
            "PASSED" if err_count == 0 else "DEGRADED",
            f"Executed {count} routed probes: Blue={blue_hits}, Green={green_hits}, Errors={err_count}.",
            latency_ms=avg_ms,
        )
        return summary

    # ------------------------------------------------------------------
    # Fault Control, Release Staging, and Rollback
    # ------------------------------------------------------------------
    def trigger_fault(self, target: str, action: str, latency_ms: int = 350) -> tuple[bool, dict]:
        if target not in ("blue", "green"):
            return False, {"error": "target must be 'blue' or 'green'."}

        import json as _json
        if action == "fail":
            code, _, raw, dt_ms = self._node_request(target, "POST", "/simulate-failure")
            ev_type = "FAULT_INJECTED"
            status_str = "WARNING"
        elif action == "recover":
            code, _, raw, dt_ms = self._node_request(target, "POST", "/simulate-recovery")
            ev_type = "NODE_RECOVERED"
            status_str = "SUCCESS"
        elif action == "latency":
            code, _, raw, dt_ms = self._node_request(target, "POST", "/api/latency", {"latency_ms": latency_ms})
            ev_type = "LATENCY_INJECTED"
            status_str = "WARNING"
        elif action == "reset":
            code, _, raw, dt_ms = self._node_request(target, "POST", "/api/reset")
            ev_type = "TELEMETRY_RESET"
            status_str = "SUCCESS"
        else:
            return False, {"error": f"Unknown fault action: {action}"}

        payload = _json.loads(raw.decode("utf-8"))
        self.log_event(ev_type, target, status_str, payload.get("message", action), latency_ms=dt_ms)
        return code < 400, payload

    def stage_and_promote(
        self,
        target: str = "green",
        version: str = "2.1.0",
        git_commit: str = "",
        canary_pct: int = 25,
        auto_promote: bool = False,
    ) -> tuple[bool, dict]:
        if target not in ("blue", "green"):
            return False, {"error": "Invalid target environment"}

        steps = []
        import json as _json
        code, _, raw, dt_ms = self._node_request(
            target,
            "POST",
            "/api/stage-release",
            {"version": version, "git_commit": git_commit},
        )
        if code >= 400:
            return False, {"error": f"Failed staging artifact on {target}", "steps": steps}
        stage_info = _json.loads(raw.decode("utf-8"))
        steps.append({"step": f"Staged v{stage_info['version']} onto {target.upper()}", "passed": True, "ms": dt_ms})

        smoke = self.run_smoke_tests(target)
        steps.append(
            {
                "step": f"Pre-flight Smoke Gate ({target.upper()})",
                "passed": smoke["passed"],
                "ms": smoke["total_latency_ms"],
            }
        )
        if not smoke["passed"]:
            self.log_event("DEPLOY_ABORTED", target, "FAILED", f"Aborted release v{version} after smoke failure.", version=version)
            return False, {"error": f"Smoke verification failed on {target.upper()}; deployment aborted.", "steps": steps, "smoke": smoke}

        if auto_promote:
            bw = 100 if target == "blue" else 0
            ok, split_res = self.set_traffic_split(bw, reason=f"Promoted v{stage_info['version']} to 100% {target.upper()}")
            steps.append({"step": f"Cutover 100% traffic -> {target.upper()}", "passed": ok, "ms": 0.0})
        else:
            pct = max(0, min(100, int(canary_pct)))
            bw = pct if target == "blue" else (100 - pct)
            ok, split_res = self.set_traffic_split(bw, reason=f"Canary release v{stage_info['version']} ({pct}% on {target.upper()})")
            steps.append({"step": f"Shifted {pct}% canary traffic -> {target.upper()}", "passed": ok, "ms": 0.0})

        return ok, {
            "target": target,
            "version": stage_info["version"],
            "git_commit": stage_info["git_commit"],
            "steps": steps,
            "smoke": smoke,
            "traffic": split_res,
        }

    def emergency_rollback(self, reason: str = "Manual emergency rollback") -> dict:
        blue = self.probe_node("blue")
        green = self.probe_node("green")
        with self._lock:
            curr_bw = self._blue_weight

        # Pick healthy fallback cluster cleanly
        if blue["healthy"] and not green["healthy"]:
            fallback = "blue"
        elif green["healthy"] and not blue["healthy"]:
            fallback = "green"
        else:
            fallback = "green" if curr_bw >= 50 else "blue"

        bw = 100 if fallback == "blue" else 0
        self.set_traffic_split(bw, reason=f"EMERGENCY ROLLBACK -> {fallback.upper()}: {reason}", force=True)
        self.log_event("EMERGENCY_ROLLBACK", fallback, "ROLLBACK", f"Rolled back 100% live traffic to {fallback.upper()} ({reason}).")
        return {
            "rolled_back_to": fallback,
            "blue_weight": bw,
            "green_weight": 100 - bw,
            "reason": reason,
        }

    def set_auto_rollback(self, enabled: bool) -> dict:
        with self._lock:
            self._auto_rollback = bool(enabled)
        self._save_router_state()
        self.log_event(
            "CIRCUIT_BREAKER",
            "guardrail",
            "ACTIVE" if enabled else "PAUSED",
            f"Auto-Rollback circuit breaker {'ENABLED' if enabled else 'DISABLED'}.",
        )
        return {"auto_rollback": self._auto_rollback}

    def evaluate_watchdog_tick(self) -> dict | None:
        """Probe active environment(s) and auto-rollback if failing."""
        with self._lock:
            if not self._auto_rollback:
                return None
            bw = self._blue_weight
            gw = self._green_weight

        active_nodes = []
        if bw > 0:
            active_nodes.append("blue")
        if gw > 0:
            active_nodes.append("green")

        states = {name: self.probe_node(name) for name in active_nodes}
        for name, st in states.items():
            if not st["healthy"]:
                self._consecutive_unhealthy[name] += 1
            else:
                self._consecutive_unhealthy[name] = 0

        for failing_name, count in self._consecutive_unhealthy.items():
            if count >= 2:
                sibling = "green" if failing_name == "blue" else "blue"
                sib_state = self.probe_node(sibling)
                if sib_state["healthy"]:
                    bw_new = 100 if sibling == "blue" else 0
                    self.set_traffic_split(
                        bw_new,
                        reason=f"Auto circuit-breaker detected {failing_name.upper()} failure; shifted 100% -> {sibling.upper()}",
                        force=True,
                    )
                    ev = self.log_event(
                        "AUTO_ROLLBACK",
                        sibling,
                        "RECOVERED",
                        f"Circuit breaker rescued traffic from failing {failing_name.upper()} -> {sibling.upper()}.",
                    )
                    self._consecutive_unhealthy = {"blue": 0, "green": 0}
                    return ev
        return None

    # ------------------------------------------------------------------
    # Progressive Phased Canary Rollout (10% -> 50% -> 100%)
    # ------------------------------------------------------------------
    def get_rollout_status(self) -> dict:
        with self._lock:
            return {
                **self._rollout_state,
                "steps": list(self._rollout_state["steps"]),
            }

    def run_progressive_rollout_sync(
        self,
        target: str = "green",
        version: str = "2.1.0",
        git_commit: str = "",
        step_delay_s: float = 1.5,
    ) -> tuple[bool, dict]:
        if target not in ("blue", "green"):
            return False, {"error": "target must be 'blue' or 'green'."}

        sibling = "green" if target == "blue" else "blue"
        steps: list[dict] = []

        def _record(label: str, passed: bool, detail: str = ""):
            entry = {
                "step": label,
                "passed": passed,
                "detail": detail,
                "time": datetime.now(timezone.utc).strftime("%H:%M:%S"),
            }
            steps.append(entry)
            with self._lock:
                self._rollout_state["phase"] = label
                self._rollout_state["steps"] = list(steps)

        with self._lock:
            self._rollout_state = {
                "active": True,
                "target": target,
                "version": version,
                "phase": "staging",
                "steps": [],
                "result": None,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": None,
            }

        import json as _json
        code, _, raw, dt_ms = self._node_request(
            target, "POST", "/api/stage-release", {"version": version, "git_commit": git_commit}
        )
        if code >= 400:
            _record(f"Stage v{version} on {target.upper()}", False, f"HTTP {code}")
            with self._lock:
                self._rollout_state["active"] = False
                self._rollout_state["result"] = "failed"
                self._rollout_state["finished_at"] = datetime.now(timezone.utc).isoformat()
            return False, self.get_rollout_status()

        staged = _json.loads(raw.decode("utf-8"))
        _record(f"Stage v{staged['version']} on {target.upper()}", True, f"commit={staged['git_commit']} ({dt_ms}ms)")

        for pct in (10, 50, 100):
            smoke = self.run_smoke_tests(target)
            _record(
                f"Smoke Gate before {pct}%",
                smoke["passed"],
                f"{sum(1 for c in smoke['checks'] if c['passed'])}/{len(smoke['checks'])} passed ({smoke['total_latency_ms']}ms)",
            )
            if not smoke["passed"]:
                bw_rb = 100 if sibling == "blue" else 0
                self.set_traffic_split(
                    bw_rb,
                    reason=f"Progressive rollout aborted at {pct}% gate; rolled back -> {sibling.upper()}",
                    force=True,
                )
                self.log_event(
                    "PROGRESSIVE_ROLLBACK",
                    sibling,
                    "ROLLBACK",
                    f"Aborted v{staged['version']} rollout onto {target.upper()} at {pct}% gate; restored 100% {sibling.upper()}.",
                    version=staged["version"],
                )
                with self._lock:
                    self._rollout_state["active"] = False
                    self._rollout_state["result"] = "rolled_back"
                    self._rollout_state["finished_at"] = datetime.now(timezone.utc).isoformat()
                return False, self.get_rollout_status()

            bw = pct if target == "blue" else (100 - pct)
            ok, _ = self.set_traffic_split(bw, reason=f"Progressive Canary Phase {pct}% -> {target.upper()} (v{staged['version']})")
            _record(f"Shift {pct}% Traffic -> {target.upper()}", ok, f"Blue={bw}% Green={100 - bw}%")
            if pct < 100 and step_delay_s > 0:
                time.sleep(step_delay_s)

        self.log_event(
            "PROGRESSIVE_COMPLETE",
            target,
            "SUCCESS",
            f"Completed zero-downtime progressive rollout v{staged['version']} -> 100% {target.upper()}.",
            version=staged["version"],
        )
        with self._lock:
            self._rollout_state["active"] = False
            self._rollout_state["phase"] = "completed"
            self._rollout_state["result"] = "success"
            self._rollout_state["finished_at"] = datetime.now(timezone.utc).isoformat()
        return True, self.get_rollout_status()

    def start_progressive_rollout(self, target: str = "green", version: str = "2.1.0", git_commit: str = "", step_delay_s: float = 1.5) -> tuple[bool, dict]:
        with self._lock:
            if self._rollout_state["active"]:
                return False, {"error": "A progressive rollout is already in progress."}
        t = threading.Thread(
            target=self.run_progressive_rollout_sync,
            args=(target, version, git_commit, step_delay_s),
            daemon=True,
        )
        t.start()
        return True, {"started": True, "target": target, "version": version}

    # ------------------------------------------------------------------
    # Prometheus, Nginx Config & Full Backend Diagnostics
    # ------------------------------------------------------------------
    def get_prometheus_metrics(self, target: str = "blue") -> dict:
        if target not in ("blue", "green"):
            target = "blue"
        try:
            code, _, raw, dt_ms = self._node_request(target, "GET", "/metrics", timeout=2.5)
            text = raw.decode("utf-8", "ignore")
            samples = []
            for line in text.splitlines():
                if not line or line.startswith("#"):
                    continue
                if any(line.startswith(p) for p in ("http_requests_total", "app_up", "cluster_environment_up", "cluster_injected_latency_ms", "app_info")):
                    parts = line.rsplit(" ", 1)
                    if len(parts) == 2:
                        samples.append({"metric": parts[0], "value": parts[1]})
            return {"target": target, "http_code": code, "latency_ms": dt_ms, "samples": samples[:30], "raw": text}
        except Exception as exc:
            return {"target": target, "http_code": 502, "samples": [], "raw": "", "error": str(exc)}

    def get_nginx_status(self) -> dict:
        upstream_path = os.path.join(self.base_dir, "nginx", "upstream-active.conf")
        default_path = os.path.join(self.base_dir, "nginx", "conf.d", "default.conf")
        upstream_text = ""
        active_upstream = "unknown"
        if os.path.exists(upstream_path):
            with open(upstream_path, "r", encoding="utf-8", errors="ignore") as f:
                upstream_text = f.read().strip()
            if "green" in upstream_text:
                active_upstream = "green"
            elif "blue" in upstream_text:
                active_upstream = "blue"

        default_text = ""
        if os.path.exists(default_path):
            with open(default_path, "r", encoding="utf-8", errors="ignore") as f:
                default_text = f.read()

        ingress_live = {"reachable": False, "http_code": 0, "status_text": ""}
        if self._clients["blue"] is None:
            try:
                r = requests.get("http://127.0.0.1:80/nginx-status", timeout=1.0)
                ingress_live = {"reachable": r.status_code == 200, "http_code": r.status_code, "status_text": r.text.strip()}
            except Exception as exc:
                ingress_live["error"] = str(exc)

        return {
            "active_upstream": active_upstream,
            "upstream_conf_path": upstream_path,
            "upstream_conf": upstream_text,
            "default_conf": default_text,
            "ingress_live": ingress_live,
        }

    def get_backend_diagnostics(self) -> dict:
        # 1. Verify SQLite read/write connectivity
        db_ok = False
        event_count = 0
        try:
            conn = sqlite3.connect(self.db_path)
            event_count = conn.execute("SELECT COUNT(*) FROM release_events").fetchone()[0]
            conn.close()
            db_ok = True
        except Exception:
            db_ok = False

        blue = self.probe_node("blue")
        green = self.probe_node("green")
        tf_info = infra_tools.get_terraform_info(self.infra_dir, "dev")
        ans_info = infra_tools.get_ansible_overview(self.infra_dir)

        services = [
            {"name": "Release Console DB (SQLite)", "target": self.db_path, "healthy": db_ok, "detail": f"{event_count} audit records"},
            {"name": "Blue Application Node (:8001)", "target": self.blue_url, "healthy": blue["healthy"], "detail": f"v{blue['version']} ({blue['probe_latency_ms']}ms)"},
            {"name": "Green Application Node (:8002)", "target": self.green_url, "healthy": green["healthy"], "detail": f"v{green['version']} ({green['probe_latency_ms']}ms)"},
            {"name": "Terraform CLI IaC", "target": tf_info["cli_path"], "healthy": tf_info["available"], "detail": f"v{tf_info['version']} ({len(tf_info['modules'])} modules)"},
            {"name": "Ansible Automation", "target": os.path.join(self.infra_dir, "ansible"), "healthy": len(ans_info["playbooks"]) > 0, "detail": f"{len(ans_info['playbooks'])} playbooks, {len(ans_info['roles'])} roles"},
        ]

        if self._clients["blue"] is None:
            for svc_name, probe_url in [
                ("Nginx Ingress Proxy (:80)", "http://127.0.0.1:80/nginx-status"),
                ("Forkline Gateway (:8000)", f"{self.gateway_url}/api/gateway/status"),
                ("Spring Boot Core API (:8088)", "http://127.0.0.1:8088/api/health"),
            ]:
                try:
                    t0 = time.perf_counter()
                    r = requests.get(probe_url, timeout=1.0)
                    ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    services.append({"name": svc_name, "target": probe_url, "healthy": r.status_code < 400, "detail": f"HTTP {r.status_code} ({ms}ms)"})
                except Exception:
                    services.append({"name": svc_name, "target": probe_url, "healthy": False, "detail": "Offline / Unreachable"})

            for conn_item in self.vault.list_connections():
                services.append(
                    {
                        "name": f"{conn_item['tool'].upper()} Account",
                        "target": conn_item["config"].get("url") or conn_item["config"].get("region") or conn_item["tool"],
                        "healthy": conn_item["connected"],
                        "detail": conn_item["identity"] if conn_item["connected"] else (conn_item["last_error"] or "Disconnected — sign in via Connections"),
                    }
                )

        return {
            "status": "UP" if db_ok else "DEGRADED",
            "db_healthy": db_ok,
            "audit_event_count": event_count,
            "services": services,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    # ------------------------------------------------------------------
    # Real Account Connections & Automation Vault (All 8 Tools)
    # ------------------------------------------------------------------
    def connections_list(self) -> dict:
        return {
            "connections": self.vault.list_connections(),
            "automation_logs": self.vault.get_automation_logs(25),
        }

    def connections_connect(self, tool: str, payload: dict) -> tuple[bool, dict]:
        ok, res = self.vault.save_and_verify_connection(tool, payload)
        self.log_event(
            f"CONNECT_{tool.upper()}",
            tool,
            "CONNECTED" if ok else "FAILED",
            res.get("identity") if ok else res.get("last_error", "Connection failed"),
        )
        return ok, res

    def connections_disconnect(self, tool: str) -> dict:
        res = self.vault.disconnect_tool(tool)
        self.log_event(f"DISCONNECT_{tool.upper()}", tool, "DISCONNECTED", f"Disconnected {tool.upper()} account.")
        return res

    def connections_automate(self, deploy_env: str = "green", app_version: str = "2.0.0") -> dict:
        summary = self.vault.run_automated_pipeline(deploy_env=deploy_env, app_version=app_version)
        self.log_event(
            "AUTOMATE_STACK",
            deploy_env,
            "PASSED" if summary["failed"] == 0 else "WARNING",
            f"Automated pipeline: {summary['passed']} passed, {summary['failed']} failed, {summary['skipped']} disconnected.",
            version=app_version,
        )
        return summary

    # Real Tool Execution Wrappers
    def aws_overview(self) -> tuple[bool, dict]:
        return self.vault.aws_overview()

    def aws_ecr_login(self) -> tuple[bool, dict]:
        return self.vault.aws_ecr_login_docker()

    def docker_status(self) -> dict:
        meta, pub, _ = self.vault.get_raw_credentials("docker")
        data = docker_manager.get_containers(pub.get("host", ""))
        return {"connected": meta["connected"], "identity": meta.get("identity", ""), **data}

    def docker_action(self, container: str, action: str) -> tuple[bool, dict]:
        _, pub, _ = self.vault.get_raw_credentials("docker")
        ok, msg = docker_manager.container_action(container, action, pub.get("host", ""))
        self.log_event("DOCKER_ACTION", container, "PASSED" if ok else "FAILED", msg)
        return ok, {"success": ok, "container": container, "message": msg}

    def docker_compose(self, action: str, services: list[str] | None = None) -> tuple[bool, dict]:
        ok, res = self.vault.docker_compose_action(action, services)
        self.log_event("DOCKER_COMPOSE", action, "PASSED" if ok else "FAILED", res.get("stderr") or res.get("stdout") or action)
        return ok, res

    def docker_logs(self, container: str, tail: int = 80) -> tuple[bool, dict]:
        _, pub, _ = self.vault.get_raw_credentials("docker")
        ok, out = docker_manager.get_logs(container, tail, pub.get("host", ""))
        return ok, {"success": ok, "container": container, "logs": out}

    def docker_build(self, dockerfile: str, tag: str) -> tuple[bool, dict]:
        meta, pub, _ = self.vault.get_raw_credentials("docker")
        if not meta["connected"]:
            return False, {"connected": False, "error": "Docker is not connected."}
        ok, out = docker_manager.build_image(dockerfile, tag, pub.get("host", ""))
        self.log_event("DOCKER_BUILD", tag, "PASSED" if ok else "FAILED", f"docker build {tag}")
        return ok, {"success": ok, "tag": tag, "log": out}

    def docker_files(self) -> dict:
        return docker_manager.get_docker_files()

    def docker_start_desktop(self) -> tuple[bool, dict]:
        exe = r"C:\Program Files\Docker\Docker\Docker Desktop.exe"
        if not os.path.exists(exe):
            return False, {"error": "Docker Desktop executable not found at default path."}
        subprocess.Popen([exe])
        return True, {"started": True, "message": "Launched Docker Desktop; wait ~20s then re-test Docker connection."}

    def jenkins_jobs(self) -> tuple[bool, dict]:
        return self.vault.jenkins_jobs()

    def jenkins_provision(self, job_name: str = "blue-green-deployment") -> tuple[bool, dict]:
        return self.vault.jenkins_provision_pipeline(job_name)

    def jenkins_trigger(self, job_name: str = "blue-green-deployment") -> tuple[bool, dict]:
        return self.vault.jenkins_trigger_build(job_name)

    def jenkins_details(self, job_name: str = "blue-green-deployment") -> tuple[bool, dict]:
        return self.vault.jenkins_job_details(job_name)

    def prometheus_query(self, query: str) -> tuple[bool, dict]:
        return self.vault.prometheus_query(query)

    def prometheus_targets(self) -> tuple[bool, dict]:
        return self.vault.prometheus_targets()

    def grafana_overview(self) -> tuple[bool, dict]:
        return self.vault.grafana_overview()

    def grafana_provision(self) -> tuple[bool, dict]:
        return self.vault.grafana_provision()

    def nagios_status(self) -> tuple[bool, dict]:
        return self.vault.nagios_status()

    def nagios_recheck(self, host: str = "app-blue") -> tuple[bool, dict]:
        return self.vault.nagios_recheck(host)

    # ------------------------------------------------------------------
    # Terraform IaC & Ansible Automation Integrations (Connected Real CLI)
    # ------------------------------------------------------------------
    def terraform_info(self, env: str = "dev") -> dict:
        info = infra_tools.get_terraform_info(self.infra_dir, env)
        meta, _, _ = self.vault.get_raw_credentials("terraform")
        info["connected"] = meta["connected"]
        return info

    def terraform_outputs(self, env: str = "dev") -> tuple[bool, dict]:
        return infra_tools.run_terraform_exec(self.vault, "outputs", env)

    def terraform_resources(self, env: str = "dev") -> dict:
        return infra_tools.get_terraform_resources(self.infra_dir, env)

    def terraform_validate(self, env: str = "dev") -> tuple[bool, dict]:
        ok, res = infra_tools.run_terraform_exec(self.vault, "validate", env)
        self.log_event(
            "TERRAFORM_VALIDATE",
            f"tf:{env}",
            "PASSED" if ok else "FAILED",
            f"Terraform validate ({env}): {'VALID' if ok else res.get('error', 'invalid')}",
        )
        return ok, res

    def terraform_plan(self, env: str = "dev") -> tuple[bool, dict]:
        t0 = time.perf_counter()
        ok, res = infra_tools.run_terraform_exec(self.vault, "plan", env)
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self.log_event(
            "TERRAFORM_PLAN",
            f"tf:{env}",
            "PASSED" if ok else "FAILED",
            f"Executed terraform plan -refresh=false in {env} workspace.",
            latency_ms=dt_ms,
        )
        return ok, res

    def terraform_apply(self, env: str = "dev", confirm_apply: bool = False) -> tuple[bool, dict]:
        ok, res = infra_tools.run_terraform_exec(self.vault, "apply", env, confirm_apply=confirm_apply)
        self.log_event(
            "TERRAFORM_APPLY",
            f"tf:{env}",
            "PASSED" if ok else "FAILED",
            f"Executed terraform apply in {env} workspace." if ok else res.get("error", "Terraform apply blocked/failed"),
        )
        return ok, res

    def ansible_overview(self) -> dict:
        ov = infra_tools.get_ansible_overview(self.infra_dir)
        meta, pub, _ = self.vault.get_raw_credentials("ansible")
        ov["connected"] = meta["connected"]
        ov["connection_config"] = pub
        return ov

    def ansible_playbook(self, filename: str) -> tuple[bool, dict]:
        return infra_tools.get_ansible_playbook_content(self.infra_dir, filename)

    def ansible_ping(self) -> tuple[bool, dict]:
        return self.vault.ansible_ping_real()

    def ansible_run(self, playbook: str = "cloud_deploy.yml", deploy_env: str = "blue", app_version: str = "", hosts_override: str = "", sync_traffic: bool = True) -> tuple[bool, dict]:
        env_clean = (deploy_env or "blue").strip().lower()
        if env_clean not in ("blue", "green"):
            return False, {"error": "deploy_env must be 'blue' or 'green'."}

        t0 = time.perf_counter()
        if not app_version:
            app_version = self.probe_node(env_clean).get("version") or ("1.0.0" if env_clean == "blue" else "2.0.0")

        ok, run_res = self.vault.ansible_run_real(
            playbook=playbook,
            deploy_env=env_clean,
            app_version=app_version,
            hosts_override=hosts_override,
        )
        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        if not ok and run_res.get("connected") is False:
            return False, run_res

        if ok and app_version:
            try:
                self._node_request(env_clean, "POST", "/api/stage-release", {"version": app_version})
            except Exception:
                pass

        traffic_res = None
        if ok and sync_traffic:
            bw = 100 if env_clean == "blue" else 0
            split_ok, traffic_res = self.set_traffic_split(
                bw, reason=f"Real Ansible {playbook} provisioned {env_clean.upper()} (v{app_version})"
            )
            if not split_ok:
                ok = False

        self.log_event(
            "ANSIBLE_RUN",
            env_clean,
            "PASSED" if ok else "WARNING",
            f"Ran real Ansible playbook '{playbook}' targeting {env_clean.upper()} v{app_version}.",
            version=app_version,
            latency_ms=dt_ms,
        )
        return ok, {
            "success": ok,
            "playbook": playbook,
            "deploy_env": env_clean,
            "app_version": app_version,
            "log": run_res.get("log", ""),
            "mode": run_res.get("mode", ""),
            "traffic": traffic_res,
            "duration_ms": dt_ms,
        }
