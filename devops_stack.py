"""
Cloud Release Application Runtime Launcher.

Starts ONLY the real Flask application clusters and local ingress proxy:
  - Port 8001: Blue Flask Application (v1.0.0)
  - Port 8002: Green Flask Application (v2.0.0)
  - Port 80:   Ingress HTTP Proxy routing dynamically via nginx/upstream-active.conf

All external DevOps services (Jenkins :8085, Prometheus :9090, Grafana :3000,
Nagios :8089, Ansible) are NOT simulated here — connect real running containers
via docker-compose.yml or remote tool accounts inside the Connections Hub.
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from socketserver import ThreadingMixIn
import threading
import time
import urllib.error
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPSTREAM_CONF = os.path.join(BASE_DIR, "nginx", "upstream-active.conf")


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


def get_active_target() -> str:
    if os.path.exists(UPSTREAM_CONF):
        try:
            with open(UPSTREAM_CONF, "r", encoding="utf-8") as f:
                content = f.read()
                if "green" in content:
                    return "green"
                if "blue" in content:
                    return "blue"
        except Exception:
            pass
    return "blue"


class IngressProxyHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_HEAD(self): self.handle_proxy("HEAD")
    def do_GET(self): self.handle_proxy("GET")
    def do_POST(self): self.handle_proxy("POST")
    def do_PUT(self): self.handle_proxy("PUT")
    def do_DELETE(self): self.handle_proxy("DELETE")

    def handle_proxy(self, method: str):
        active = get_active_target()
        target_port = 8001 if active == "blue" else 8002
        target_url = f"http://127.0.0.1:{target_port}{self.path}"

        if self.path == "/nginx-status":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("X-Ingress-Cluster", active)
            self.end_headers()
            self.wfile.write(f"Ingress Target: {active.upper()} (:{target_port})\n".encode())
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length > 0 else None

        req_headers = {
            k: v
            for k, v in self.headers.items()
            if k.lower() not in ("host", "connection")
        }
        req_headers["Host"] = f"127.0.0.1:{target_port}"
        req_headers["X-Forwarded-For"] = self.client_address[0]
        req_headers["X-Ingress-Cluster"] = active

        try:
            req = urllib.request.Request(target_url, data=body, headers=req_headers, method=method)
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.send_response(resp.status)
                for k, v in resp.headers.items():
                    if k.lower() not in ("content-length", "transfer-encoding", "connection"):
                        self.send_header(k, v)
                data = resp.read()
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Ingress-Cluster", active)
                self.send_header("X-Ingress-Target-Port", str(target_port))
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as e:
            err_data = e.read()
            self.send_response(e.code)
            self.send_header("Content-Length", str(len(err_data)))
            self.send_header("X-Ingress-Cluster", active)
            self.end_headers()
            self.wfile.write(err_data)
        except Exception as e:
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": "Bad Gateway", "ingress_target": active, "detail": str(e)}).encode())


def run_ingress_proxy():
    try:
        server = ThreadedHTTPServer(("0.0.0.0", 80), IngressProxyHandler)
        print("[INGRESS] Port 80 active -> routing dynamically to Blue (:8001) / Green (:8002)")
        server.serve_forever()
    except Exception as e:
        print("[INGRESS] Port 80 bind note (normal if Docker Nginx is running on :80):", e)


def run_blue_app():
    from werkzeug.serving import run_simple
    from app.app import create_app

    app = create_app(env_name="blue", version_str="1.0.0", port=8001)
    print("[BLUE] Blue Production Cluster active on http://127.0.0.1:8001")
    run_simple("0.0.0.0", 8001, app, threaded=True, use_reloader=False)


def run_green_app():
    from werkzeug.serving import run_simple
    from app.app import create_app

    app = create_app(env_name="green", version_str="2.0.0", port=8002)
    print("[GREEN] Green Candidate Cluster active on http://127.0.0.1:8002")
    run_simple("0.0.0.0", 8002, app, threaded=True, use_reloader=False)


if __name__ == "__main__":
    print("=" * 68)
    print("REAL APP RUNTIMES STARTING (BLUE :8001, GREEN :8002, INGRESS :80)")
    print("External DevOps engines (Jenkins/Prometheus/Grafana/Nagios) must be real services.")
    print("=" * 68)
    for target_fn, name in ((run_blue_app, "blue-8001"), (run_green_app, "green-8002"), (run_ingress_proxy, "ingress-80")):
        threading.Thread(target=target_fn, name=name, daemon=True).start()
        time.sleep(0.3)

    while True:
        time.sleep(1)
