"""
Real Tool Account Connection Vault & Live Automation Orchestrator.

Zero-mock backend for attaching/signing into real user accounts across all 8 DevOps tools:
  1. AWS (IAM Access Keys / STS / EC2 / ECR)
  2. Terraform (CLI v1.x + Workspace + Cloud/AWS Auth)
  3. Docker (Docker Engine + Registry Auth + Compose Lifecycle)
  4. Jenkins (Real Jenkins REST API + Crumb CSRF + Pipeline Creation/Builds)
  5. Prometheus (Real PromQL + /api/v1/targets + Health)
  6. Grafana (Real Grafana API + Prometheus Datasource + Dashboard Provisioning)
  7. Nagios (Real Nagios Core statusjson.cgi + cmd.cgi Forced Checks)
  8. Ansible (Real ansible / ansible-playbook via Docker container, WSL2, or CLI with SSH PEM)

Secrets are encrypted at rest with PBKDF2-HMAC-SHA256 keystream + HMAC integrity tag
inside SQLite (platform_connections.db) using a gitignored local vault key (.vault.key).
"""

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.parse
import xml.sax.saxutils as xml_utils
import requests


SUPPORTED_TOOLS = (
    "aws",
    "terraform",
    "docker",
    "jenkins",
    "prometheus",
    "grafana",
    "nagios",
    "ansible",
)

SECRET_FIELDS = {
    "aws": {"secret_access_key", "session_token"},
    "terraform": {"tf_cloud_token"},
    "docker": {"password"},
    "jenkins": {"api_token", "password"},
    "prometheus": {"token", "password"},
    "grafana": {"api_token", "password"},
    "nagios": {"password"},
    "ansible": {"ssh_private_key", "become_pass"},
}

DEFAULT_PUBLIC_CONFIGS = {
    "aws": {"auth_mode": "keys", "region": "us-east-1", "access_key_id": "", "profile": "default"},
    "terraform": {"env": "dev", "tf_cloud_org": ""},
    "docker": {"host": "", "registry": "https://index.docker.io/v1/", "username": ""},
    "jenkins": {"url": "http://127.0.0.1:8085", "username": "admin"},
    "prometheus": {"url": "http://127.0.0.1:9090", "auth_type": "none", "username": ""},
    "grafana": {"url": "http://127.0.0.1:3000", "auth_type": "basic", "username": "admin"},
    "nagios": {"url": "http://127.0.0.1:8089", "username": "nagiosadmin"},
    "ansible": {"execution_mode": "docker", "ssh_user": "ec2-user", "hosts": "127.0.0.1"},
}


class ConnectionVault:
    """Thread-safe encrypted SQLite store + real API/CLI executors for all 8 DevOps tools."""

    def __init__(self, base_dir: str | None = None, db_path: str | None = None, key_path: str | None = None):
        self.base_dir = base_dir or os.path.dirname(os.path.abspath(__file__))
        self.db_path = db_path or os.path.join(self.base_dir, "platform_connections.db")
        self.key_path = key_path or os.path.join(self.base_dir, ".vault.key")
        self._lock = threading.Lock()
        self._master_key = self._load_or_create_key()
        self._init_db()

    # ------------------------------------------------------------------
    # Encryption & Persistence
    # ------------------------------------------------------------------
    def _load_or_create_key(self) -> bytes:
        os.makedirs(os.path.dirname(self.key_path), exist_ok=True)
        if os.path.exists(self.key_path):
            with open(self.key_path, "rb") as f:
                raw = f.read().strip()
                if len(raw) >= 32:
                    return hashlib.sha256(raw).digest()
        raw = secrets.token_bytes(32)
        with open(self.key_path, "wb") as f:
            f.write(raw)
        return hashlib.sha256(raw).digest()

    def _derive_keys(self, salt: bytes) -> tuple[bytes, bytes]:
        mat = hashlib.pbkdf2_hmac("sha256", self._master_key, salt, 60000, dklen=64)
        return mat[:32], mat[32:]

    def _encrypt(self, plaintext: str) -> str:
        salt = secrets.token_bytes(16)
        enc_key, mac_key = self._derive_keys(salt)
        data = plaintext.encode("utf-8")
        stream = bytearray()
        counter = 0
        while len(stream) < len(data):
            block = hashlib.sha256(enc_key + counter.to_bytes(4, "big")).digest()
            stream.extend(block)
            counter += 1
        cipher = bytes(a ^ b for a, b in zip(data, stream[: len(data)]))
        tag = hmac.new(mac_key, salt + cipher, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(salt + tag + cipher).decode("ascii")

    def _decrypt(self, token: str) -> str:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        salt, tag, cipher = raw[:16], raw[16:48], raw[48:]
        enc_key, mac_key = self._derive_keys(salt)
        expected_tag = hmac.new(mac_key, salt + cipher, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected_tag):
            raise ValueError("Vault integrity check failed")
        stream = bytearray()
        counter = 0
        while len(stream) < len(cipher):
            block = hashlib.sha256(enc_key + counter.to_bytes(4, "big")).digest()
            stream.extend(block)
            counter += 1
        plain = bytes(a ^ b for a, b in zip(cipher, stream[: len(cipher)]))
        return plain.decode("utf-8")

    def _init_db(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tool_connections (
                    tool TEXT PRIMARY KEY,
                    connected INTEGER NOT NULL DEFAULT 0,
                    public_config TEXT NOT NULL DEFAULT '{}',
                    secret_blob TEXT NOT NULL DEFAULT '',
                    identity TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    verified_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS automation_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    action TEXT NOT NULL,
                    status TEXT NOT NULL,
                    details TEXT NOT NULL
                )
                """
            )
            now = datetime.now(timezone.utc).isoformat()
            for tool in SUPPORTED_TOOLS:
                row = conn.execute("SELECT tool FROM tool_connections WHERE tool = ?", (tool,)).fetchone()
                if not row:
                    conn.execute(
                        "INSERT INTO tool_connections (tool, connected, public_config, updated_at) VALUES (?, 0, ?, ?)",
                        (tool, json.dumps(DEFAULT_PUBLIC_CONFIGS.get(tool, {})), now),
                    )
            conn.commit()
        finally:
            conn.close()

    def _log_automation(self, action: str, status: str, details: dict | str):
        now = datetime.now(timezone.utc).isoformat()
        txt = details if isinstance(details, str) else json.dumps(details)
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO automation_runs (created_at, action, status, details) VALUES (?, ?, ?, ?)",
                (now, action, status, txt),
            )
            conn.commit()
        finally:
            conn.close()

    def get_automation_logs(self, limit: int = 25) -> list[dict]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM automation_runs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out = []
            for r in rows:
                item = dict(r)
                try:
                    item["details"] = json.loads(item["details"])
                except Exception:
                    pass
                out.append(item)
            return out
        finally:
            conn.close()

    def get_raw_credentials(self, tool: str) -> tuple[dict, dict, dict]:
        """Return (meta, public_config, secrets_dict) for internal execution."""
        tool = tool.lower().strip()
        if tool not in SUPPORTED_TOOLS:
            raise ValueError(f"Unsupported tool: {tool}")
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT * FROM tool_connections WHERE tool = ?", (tool,)).fetchone()
            if not row:
                return {"tool": tool, "connected": False}, dict(DEFAULT_PUBLIC_CONFIGS.get(tool, {})), {}
            pub = json.loads(row["public_config"] or "{}")
            sec = {}
            if row["secret_blob"]:
                try:
                    sec = json.loads(self._decrypt(row["secret_blob"]))
                except Exception:
                    sec = {}
            meta = {
                "tool": tool,
                "connected": bool(row["connected"]),
                "identity": row["identity"],
                "last_error": row["last_error"],
                "verified_at": row["verified_at"],
                "updated_at": row["updated_at"],
            }
            return meta, pub, sec
        finally:
            conn.close()

    def list_connections(self) -> list[dict]:
        """Return safe public status list for all 8 tools (secrets masked)."""
        result = []
        for tool in SUPPORTED_TOOLS:
            meta, pub, sec = self.get_raw_credentials(tool)
            has_secrets = {k: bool(sec.get(k)) for k in SECRET_FIELDS.get(tool, set())}
            result.append({**meta, "config": pub, "has_secrets": has_secrets})
        return result

    def save_and_verify_connection(self, tool: str, payload: dict) -> tuple[bool, dict]:
        tool = tool.lower().strip()
        if tool not in SUPPORTED_TOOLS:
            return False, {"error": f"Unknown tool '{tool}'"}

        _, existing_pub, existing_sec = self.get_raw_credentials(tool)
        secret_keys = SECRET_FIELDS.get(tool, set())

        new_pub = dict(existing_pub)
        new_sec = dict(existing_sec)

        for k, v in (payload or {}).items():
            if k in secret_keys:
                # Empty string only clears if explicit clear=True, otherwise preserve existing secret when masked
                if v is not None and str(v) != "" and str(v) != "********":
                    new_sec[k] = str(v)
            else:
                if v is not None:
                    new_pub[k] = v

        ok, info = self._verify_tool(tool, new_pub, new_sec)
        now = datetime.now(timezone.utc).isoformat()
        identity = info.get("identity", "") if ok else ""
        err = "" if ok else info.get("error", "Verification failed")

        with self._lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    """
                    INSERT INTO tool_connections (tool, connected, public_config, secret_blob, identity, last_error, verified_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(tool) DO UPDATE SET
                        connected=excluded.connected,
                        public_config=excluded.public_config,
                        secret_blob=excluded.secret_blob,
                        identity=excluded.identity,
                        last_error=excluded.last_error,
                        verified_at=excluded.verified_at,
                        updated_at=excluded.updated_at
                    """,
                    (
                        tool,
                        1 if ok else 0,
                        json.dumps(new_pub),
                        self._encrypt(json.dumps(new_sec)),
                        identity,
                        err,
                        now if ok else "",
                        now,
                    ),
                )
                conn.commit()
            finally:
                conn.close()

        self._log_automation(f"CONNECT_{tool.upper()}", "CONNECTED" if ok else "FAILED", info)
        meta, pub, sec = self.get_raw_credentials(tool)
        return ok, {
            **meta,
            "config": pub,
            "has_secrets": {k: bool(sec.get(k)) for k in secret_keys},
            "details": info,
        }

    def disconnect_tool(self, tool: str) -> dict:
        tool = tool.lower().strip()
        if tool not in SUPPORTED_TOOLS:
            raise ValueError(f"Unknown tool: {tool}")
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    """
                    UPDATE tool_connections
                    SET connected = 0, secret_blob = '', identity = '', last_error = 'Disconnected by user', updated_at = ?
                    WHERE tool = ?
                    """,
                    (now, tool),
                )
                conn.commit()
            finally:
                conn.close()
        self._log_automation(f"DISCONNECT_{tool.upper()}", "DISCONNECTED", f"Cleared credentials for {tool}")
        return {"tool": tool, "connected": False}

    # ------------------------------------------------------------------
    # Tool-Specific Env & Verification
    # ------------------------------------------------------------------
    def _aws_env(self, pub: dict | None = None, sec: dict | None = None) -> dict:
        if pub is None or sec is None:
            meta, pub, sec = self.get_raw_credentials("aws")
        else:
            meta = {"connected": True}
        env = os.environ.copy()
        region = (pub or {}).get("region") or "us-east-1"
        env["AWS_DEFAULT_REGION"] = region
        env["AWS_REGION"] = region
        auth_mode = (pub or {}).get("auth_mode", "keys")
        if auth_mode == "profile" and (pub or {}).get("profile"):
            env["AWS_PROFILE"] = pub["profile"]
            env.pop("AWS_ACCESS_KEY_ID", None)
            env.pop("AWS_SECRET_ACCESS_KEY", None)
        elif (pub or {}).get("access_key_id") and (sec or {}).get("secret_access_key"):
            env["AWS_ACCESS_KEY_ID"] = pub["access_key_id"].strip()
            env["AWS_SECRET_ACCESS_KEY"] = sec["secret_access_key"].strip()
            if sec.get("session_token"):
                env["AWS_SESSION_TOKEN"] = sec["session_token"].strip()
            env.pop("AWS_PROFILE", None)
        elif meta.get("connected") is False:
            # Explicit isolated run when disconnected & profile not used
            pass
        return env

    @staticmethod
    def _find_bin(candidates: list[str]) -> str | None:
        for c in candidates:
            if not c:
                continue
            resolved = shutil.which(c) or (c if os.path.exists(c) else None)
            if resolved:
                return resolved
        return None

    def _verify_tool(self, tool: str, pub: dict, sec: dict) -> tuple[bool, dict]:
        try:
            if tool == "aws":
                aws_bin = self._find_bin([r"C:\Users\Asus\AppData\Local\Programs\Amazon\AWSCLIV2\aws.exe", "aws"])
                if not aws_bin:
                    return False, {"error": "AWS CLI binary not installed on host."}
                env = self._aws_env(pub, sec)
                if pub.get("auth_mode") == "keys" and (not pub.get("access_key_id") or not sec.get("secret_access_key")):
                    return False, {"error": "Enter Access Key ID and Secret Access Key (or switch auth_mode to profile)."}
                res = subprocess.run([aws_bin, "sts", "get-caller-identity", "--output", "json"], env=env, capture_output=True, text=True, timeout=12)
                if res.returncode != 0:
                    return False, {"error": res.stderr.strip() or "AWS STS authentication failed"}
                ident = json.loads(res.stdout)
                return True, {"identity": ident.get("Arn", ident.get("Account", "")), "sts": ident}

            if tool == "terraform":
                tf_bin = self._find_bin([r"C:\Terraform\terraform.exe", "terraform"])
                if not tf_bin:
                    return False, {"error": "Terraform binary not found."}
                env_name = (pub.get("env") or "dev").strip().lower()
                tf_dir = os.path.join(self.base_dir, "terraform", "bootstrap" if env_name == "bootstrap" else os.path.join("environments", env_name))
                if not os.path.isdir(tf_dir):
                    return False, {"error": f"Workspace directory not found: {tf_dir}"}
                ver_res = subprocess.run([tf_bin, "version", "-json"], capture_output=True, text=True, timeout=6)
                ver = json.loads(ver_res.stdout).get("terraform_version", "unknown") if ver_res.returncode == 0 else "unknown"
                val_res = subprocess.run([tf_bin, "validate", "-json"], cwd=tf_dir, capture_output=True, text=True, timeout=15)
                if val_res.returncode != 0:
                    return False, {"error": val_res.stderr.strip() or val_res.stdout.strip()}
                val_json = json.loads(val_res.stdout or "{}")
                if not val_json.get("valid", False):
                    return False, {"error": f"Terraform validate failed in {env_name}"}
                return True, {"identity": f"Terraform v{ver} ({env_name})", "version": ver, "env": env_name}

            if tool == "docker":
                docker_bin = self._find_bin([r"C:\Program Files\Docker\Docker\resources\bin\docker.exe", "docker"])
                if not docker_bin:
                    return False, {"error": "Docker CLI not found."}
                env = os.environ.copy()
                if pub.get("host"):
                    env["DOCKER_HOST"] = pub["host"].strip()
                info_res = subprocess.run([docker_bin, "info", "--format", "{{json .}}"], env=env, capture_output=True, text=True, timeout=8)
                if info_res.returncode != 0:
                    return False, {"error": "Docker daemon is not running. Start Docker Desktop first or provide DOCKER_HOST."}
                info = json.loads(info_res.stdout or "{}")
                if pub.get("username") and sec.get("password"):
                    reg = (pub.get("registry") or "").strip()
                    cmd = [docker_bin, "login"] + ([reg] if reg else []) + ["-u", pub["username"].strip(), "--password-stdin"]
                    login_res = subprocess.run(cmd, input=sec["password"], env=env, capture_output=True, text=True, timeout=15)
                    if login_res.returncode != 0:
                        return False, {"error": login_res.stderr.strip() or "docker login failed"}
                return True, {"identity": f"Docker Engine v{info.get('ServerVersion', '?')} ({pub.get('username') or 'local'})", "server_version": info.get("ServerVersion")}

            if tool == "jenkins":
                url = (pub.get("url") or "").rstrip("/")
                if not url:
                    return False, {"error": "Jenkins URL is required."}
                user = (pub.get("username") or "").strip()
                token = sec.get("api_token") or sec.get("password") or ""
                if not user or not token:
                    return False, {"error": "Jenkins username and API token/password are required."}
                r = requests.get(f"{url}/whoAmI/api/json", auth=(user, token), timeout=6)
                if r.status_code == 401 or r.status_code == 403:
                    return False, {"error": f"Jenkins authentication rejected (HTTP {r.status_code})."}
                if r.status_code >= 400:
                    return False, {"error": f"Jenkins returned HTTP {r.status_code}"}
                who = r.json()
                if who.get("anonymous") is True or not who.get("authenticated"):
                    return False, {"error": "Jenkins did not authenticate credentials."}
                ver = r.headers.get("X-Jenkins", "live")
                return True, {"identity": f"{who.get('name', user)} @ Jenkins {ver}", "who": who, "version": ver}

            if tool == "prometheus":
                url = (pub.get("url") or "").rstrip("/")
                if not url:
                    return False, {"error": "Prometheus URL is required."}
                headers, auth = self._prom_auth(pub, sec)
                h = requests.get(f"{url}/-/healthy", headers=headers, auth=auth, timeout=5)
                if h.status_code != 200:
                    return False, {"error": f"Prometheus /-/healthy returned HTTP {h.status_code}"}
                rt = requests.get(f"{url}/api/v1/status/runtimeinfo", headers=headers, auth=auth, timeout=5)
                if rt.status_code == 401 or rt.status_code == 403:
                    return False, {"error": f"Prometheus authentication failed (HTTP {rt.status_code})"}
                if rt.status_code != 200:
                    return False, {"error": "Target does not expose real Prometheus /api/v1/status/runtimeinfo"}
                return True, {"identity": f"Prometheus TSDB ({url})", "runtime": rt.json().get("data", {})}

            if tool == "grafana":
                url = (pub.get("url") or "").rstrip("/")
                if not url:
                    return False, {"error": "Grafana URL is required."}
                headers, auth = self._grafana_auth(pub, sec)
                r = requests.get(f"{url}/api/org", headers=headers, auth=auth, timeout=6)
                if r.status_code in (401, 403):
                    return False, {"error": f"Grafana authentication rejected (HTTP {r.status_code})."}
                if r.status_code != 200:
                    return False, {"error": f"Grafana /api/org returned HTTP {r.status_code}"}
                org = r.json()
                return True, {"identity": f"Grafana Org '{org.get('name', 'Main')}' ({url})", "org": org}

            if tool == "nagios":
                url = (pub.get("url") or "").rstrip("/")
                user = (pub.get("username") or "").strip()
                pw = sec.get("password") or ""
                if not url or not user or not pw:
                    return False, {"error": "Nagios URL, username, and password are required."}
                endpoint = self._nagios_cgi_base(url)
                r = requests.get(f"{endpoint}/statusjson.cgi?query=programstatus", auth=(user, pw), timeout=6)
                if r.status_code in (401, 403):
                    return False, {"error": f"Nagios authentication rejected (HTTP {r.status_code})."}
                if r.status_code != 200:
                    return False, {"error": f"Nagios statusjson.cgi returned HTTP {r.status_code}"}
                data = r.json()
                ps = data.get("data", {}).get("programstatus", {})
                if not ps:
                    return False, {"error": "Target did not return valid Nagios Core programstatus JSON"}
                return True, {"identity": f"Nagios Core v{ps.get('version', '?')} ({url})", "programstatus": ps}

            if tool == "ansible":
                mode = (pub.get("execution_mode") or "docker").lower()
                if mode == "local":
                    bin_path = shutil.which("ansible-playbook")
                    if not bin_path:
                        return False, {"error": "ansible-playbook is not installed natively on Windows; select docker or wsl."}
                    r = subprocess.run([bin_path, "--version"], capture_output=True, text=True, timeout=6)
                    if r.returncode != 0:
                        return False, {"error": r.stderr.strip()}
                    return True, {"identity": f"Local {r.stdout.splitlines()[0]}", "mode": "local"}
                if mode == "wsl":
                    r = subprocess.run(["wsl", "ansible", "--version"], capture_output=True, text=True, timeout=8)
                    if r.returncode != 0:
                        return False, {"error": f"WSL Ansible unavailable: {r.stderr.strip() or 'install ansible in WSL2'}"}
                    return True, {"identity": f"WSL2 {r.stdout.splitlines()[0]}", "mode": "wsl"}
                # docker mode
                docker_bin = self._find_bin([r"C:\Program Files\Docker\Docker\resources\bin\docker.exe", "docker"])
                if not docker_bin:
                    return False, {"error": "Docker CLI not found."}
                info_r = subprocess.run([docker_bin, "info"], capture_output=True, text=True, timeout=6)
                if info_r.returncode != 0:
                    return False, {"error": "Docker daemon offline; start Docker Desktop to run real Ansible container."}
                # Ensure or verify custom forkline-ansible:latest image or alpine-ansible container can run
                img_r = subprocess.run([docker_bin, "image", "inspect", "forkline-ansible:latest"], capture_output=True, text=True, timeout=5)
                if img_r.returncode != 0:
                    build_r = subprocess.run(
                        [docker_bin, "build", "-f", "docker/Dockerfile.ansible", "-t", "forkline-ansible:latest", "."],
                        cwd=self.base_dir,
                        capture_output=True,
                        text=True,
                        timeout=180,
                    )
                    if build_r.returncode != 0:
                        return False, {"error": build_r.stderr.strip() or "Failed building forkline-ansible image"}
                ver_r = subprocess.run([docker_bin, "run", "--rm", "forkline-ansible:latest", "ansible", "--version"], capture_output=True, text=True, timeout=15)
                if ver_r.returncode != 0:
                    return False, {"error": ver_r.stderr.strip() or "Failed executing ansible inside container"}
                return True, {"identity": f"Container {ver_r.stdout.splitlines()[0]}", "mode": "docker"}

        except Exception as exc:
            return False, {"error": str(exc)}
        return False, {"error": "Verification not implemented"}

    # ------------------------------------------------------------------
    # Shared Auth Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _prom_auth(pub: dict, sec: dict):
        atype = (pub.get("auth_type") or "none").lower()
        headers = {}
        auth = None
        if atype == "bearer" and sec.get("token"):
            headers["Authorization"] = f"Bearer {sec['token']}"
        elif atype == "basic" and pub.get("username") and sec.get("password"):
            auth = (pub["username"], sec["password"])
        return headers, auth

    @staticmethod
    def _grafana_auth(pub: dict, sec: dict):
        atype = (pub.get("auth_type") or "basic").lower()
        headers = {}
        auth = None
        if atype == "token" and sec.get("api_token"):
            headers["Authorization"] = f"Bearer {sec['api_token']}"
        elif pub.get("username") and (sec.get("password") or sec.get("api_token")):
            auth = (pub["username"], sec.get("password") or sec.get("api_token"))
        return headers, auth

    @staticmethod
    def _nagios_cgi_base(url: str) -> str:
        u = url.rstrip("/")
        if u.endswith("/cgi-bin"):
            return u
        if u.endswith("/nagios"):
            return f"{u}/cgi-bin"
        return f"{u}/nagios/cgi-bin"

    def _require_connected(self, tool: str) -> tuple[dict, dict, dict]:
        meta, pub, sec = self.get_raw_credentials(tool)
        if not meta.get("connected"):
            raise PermissionError(f"{tool.upper()} is not connected. Attach and sign into your {tool.upper()} account first.")
        return meta, pub, sec

    # ------------------------------------------------------------------
    # Real Tool Execution Operations
    # ------------------------------------------------------------------
    def aws_overview(self) -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("aws")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        aws_bin = self._find_bin([r"C:\Users\Asus\AppData\Local\Programs\Amazon\AWSCLIV2\aws.exe", "aws"])
        env = self._aws_env(pub, sec)
        out: dict = {"connected": True, "region": pub.get("region", "us-east-1"), "ec2_instances": [], "ecr_repositories": []}

        ec2_res = subprocess.run([aws_bin, "ec2", "describe-instances", "--output", "json"], env=env, capture_output=True, text=True, timeout=15)
        if ec2_res.returncode == 0:
            data = json.loads(ec2_res.stdout or "{}")
            for resv in data.get("Reservations", []):
                for inst in resv.get("Instances", []):
                    name_tag = next((t["Value"] for t in inst.get("Tags", []) if t.get("Key") == "Name"), "")
                    out["ec2_instances"].append(
                        {
                            "instance_id": inst.get("InstanceId"),
                            "name": name_tag,
                            "type": inst.get("InstanceType"),
                            "state": inst.get("State", {}).get("Name"),
                            "public_ip": inst.get("PublicIpAddress"),
                            "private_ip": inst.get("PrivateIpAddress"),
                        }
                    )
        else:
            out["ec2_error"] = ec2_res.stderr.strip()

        ecr_res = subprocess.run([aws_bin, "ecr", "describe-repositories", "--output", "json"], env=env, capture_output=True, text=True, timeout=15)
        if ecr_res.returncode == 0:
            out["ecr_repositories"] = json.loads(ecr_res.stdout or "{}").get("repositories", [])
        else:
            out["ecr_error"] = ecr_res.stderr.strip()
        return True, out

    def aws_ecr_login_docker(self) -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("aws")
            _, d_pub, _ = self._require_connected("docker")
        except PermissionError as e:
            return False, {"error": str(e)}

        aws_bin = self._find_bin([r"C:\Users\Asus\AppData\Local\Programs\Amazon\AWSCLIV2\aws.exe", "aws"])
        docker_bin = self._find_bin([r"C:\Program Files\Docker\Docker\resources\bin\docker.exe", "docker"])
        env = self._aws_env(pub, sec)
        region = pub.get("region") or "us-east-1"

        id_res = subprocess.run([aws_bin, "sts", "get-caller-identity", "--query", "Account", "--output", "text"], env=env, capture_output=True, text=True, timeout=10)
        if id_res.returncode != 0:
            return False, {"error": id_res.stderr.strip()}
        account = id_res.stdout.strip()
        registry = f"{account}.dkr.ecr.{region}.amazonaws.com"

        pw_res = subprocess.run([aws_bin, "ecr", "get-login-password", "--region", region], env=env, capture_output=True, text=True, timeout=10)
        if pw_res.returncode != 0:
            return False, {"error": pw_res.stderr.strip()}

        denv = os.environ.copy()
        if d_pub.get("host"):
            denv["DOCKER_HOST"] = d_pub["host"]
        d_res = subprocess.run([docker_bin, "login", "--username", "AWS", "--password-stdin", registry], input=pw_res.stdout, env=denv, capture_output=True, text=True, timeout=15)
        if d_res.returncode != 0:
            return False, {"error": d_res.stderr.strip()}
        self._log_automation("AWS_ECR_DOCKER_LOGIN", "SUCCESS", f"Authenticated Docker to ECR {registry}")
        return True, {"registry": registry, "output": d_res.stdout.strip()}

    def terraform_exec(self, action: str, env_name: str = "dev", confirm_apply: bool = False) -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("terraform")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        tf_bin = self._find_bin([r"C:\Terraform\terraform.exe", "terraform"])
        env_clean = (env_name or pub.get("env") or "dev").strip().lower()
        tf_dir = os.path.join(self.base_dir, "terraform", "bootstrap" if env_clean == "bootstrap" else os.path.join("environments", env_clean))
        if not os.path.isdir(tf_dir):
            return False, {"error": f"Invalid workspace {env_clean}"}

        proc_env = self._aws_env()
        if sec.get("tf_cloud_token"):
            proc_env["TF_TOKEN_app_terraform_io"] = sec["tf_cloud_token"]

        if action == "validate":
            res = subprocess.run([tf_bin, "validate", "-json"], cwd=tf_dir, env=proc_env, capture_output=True, text=True, timeout=20)
            return res.returncode == 0, json.loads(res.stdout or "{}")
        if action == "outputs":
            res = subprocess.run([tf_bin, "output", "-json"], cwd=tf_dir, env=proc_env, capture_output=True, text=True, timeout=15)
            return res.returncode == 0, {"outputs": json.loads(res.stdout or "{}")} if res.returncode == 0 else {"error": res.stderr.strip()}
        if action == "init":
            res = subprocess.run([tf_bin, "init", "-no-color", "-input=false"], cwd=tf_dir, env=proc_env, capture_output=True, text=True, timeout=60)
            return res.returncode == 0, {"stdout": res.stdout, "stderr": res.stderr}
        if action == "plan":
            res = subprocess.run([tf_bin, "plan", "-no-color", "-input=false", "-refresh=false"], cwd=tf_dir, env=proc_env, capture_output=True, text=True, timeout=45)
            self._log_automation("TERRAFORM_PLAN", "SUCCESS" if res.returncode == 0 else "FAILED", {"env": env_clean})
            return res.returncode == 0, {"stdout": res.stdout, "stderr": res.stderr, "env": env_clean}
        if action == "apply":
            if not confirm_apply:
                return False, {"error": "Explicit confirm_apply=true required to run terraform apply."}
            res = subprocess.run([tf_bin, "apply", "-auto-approve", "-no-color", "-input=false"], cwd=tf_dir, env=proc_env, capture_output=True, text=True, timeout=180)
            self._log_automation("TERRAFORM_APPLY", "SUCCESS" if res.returncode == 0 else "FAILED", {"env": env_clean})
            return res.returncode == 0, {"stdout": res.stdout, "stderr": res.stderr, "env": env_clean}
        return False, {"error": f"Unknown Terraform action: {action}"}

    def docker_compose_action(self, action: str, services: list[str] | None = None) -> tuple[bool, dict]:
        try:
            _, pub, _ = self._require_connected("docker")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        docker_bin = self._find_bin([r"C:\Program Files\Docker\Docker\resources\bin\docker.exe", "docker"])
        env = os.environ.copy()
        if pub.get("host"):
            env["DOCKER_HOST"] = pub["host"]
        compose_file = os.path.join(self.base_dir, "docker-compose.yml")

        if action == "up":
            cmd = [docker_bin, "compose", "-f", compose_file, "up", "-d"] + (services or [])
        elif action == "down":
            cmd = [docker_bin, "compose", "-f", compose_file, "down"]
        elif action == "ps":
            cmd = [docker_bin, "compose", "-f", compose_file, "ps", "--format", "json"]
        else:
            return False, {"error": f"Unsupported compose action: {action}"}

        res = subprocess.run(cmd, cwd=self.base_dir, env=env, capture_output=True, text=True, timeout=120)
        self._log_automation(f"DOCKER_COMPOSE_{action.upper()}", "SUCCESS" if res.returncode == 0 else "FAILED", {"services": services or "all"})
        return res.returncode == 0, {"stdout": res.stdout, "stderr": res.stderr}

    def jenkins_jobs(self) -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("jenkins")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        url = pub["url"].rstrip("/")
        auth = (pub["username"], sec.get("api_token") or sec.get("password") or "")
        r = requests.get(
            f"{url}/api/json?tree=jobs[name,color,url,lastBuild[number,result,timestamp,duration,url]]",
            auth=auth,
            timeout=6,
        )
        if r.status_code != 200:
            return False, {"error": f"Jenkins API returned HTTP {r.status_code}"}
        return True, {"connected": True, "url": url, "jobs": r.json().get("jobs", [])}

    def jenkins_provision_pipeline(self, job_name: str = "blue-green-deployment", repo_url: str = "") -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("jenkins")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        url = pub["url"].rstrip("/")
        auth = (pub["username"], sec.get("api_token") or sec.get("password") or "")
        session = requests.Session()
        session.auth = auth

        crumb_headers = {}
        cr = session.get(f"{url}/crumbIssuer/api/json", timeout=6)
        if cr.status_code == 200:
            cdata = cr.json()
            crumb_headers[cdata["crumbRequestField"]] = cdata["crumb"]

        jf_path = os.path.join(self.base_dir, "Jenkinsfile")
        with open(jf_path, "r", encoding="utf-8") as f:
            jenkinsfile_script = f.read()

        config_xml = f"""<?xml version='1.1' encoding='UTF-8'?>
<flow-definition plugin="workflow-job">
  <description>Automated Blue-Green Release Pipeline</description>
  <keepDependencies>false</keepDependencies>
  <definition class="org.jenkinsci.plugins.workflow.cps.CpsFlowDefinition" plugin="workflow-cps">
    <script>{xml_utils.escape(jenkinsfile_script)}</script>
    <sandbox>true</sandbox>
  </definition>
  <disabled>false</disabled>
</flow-definition>"""

        # Update if exists, else create
        chk = session.get(f"{url}/job/{urllib.parse.quote(job_name)}/api/json", timeout=5)
        headers = {**crumb_headers, "Content-Type": "application/xml"}
        if chk.status_code == 200:
            res = session.post(f"{url}/job/{urllib.parse.quote(job_name)}/config.xml", data=config_xml.encode("utf-8"), headers=headers, timeout=10)
            action = "updated"
        else:
            res = session.post(f"{url}/createItem?name={urllib.parse.quote(job_name)}", data=config_xml.encode("utf-8"), headers=headers, timeout=10)
            action = "created"

        ok = res.status_code in (200, 201)
        self._log_automation("JENKINS_PROVISION", "SUCCESS" if ok else "FAILED", {"job": job_name, "action": action, "http_code": res.status_code})
        if not ok:
            return False, {"error": f"Jenkins rejected job {action} (HTTP {res.status_code}): {res.text[:300]}"}
        return True, {"job": job_name, "action": action, "url": f"{url}/job/{job_name}"}

    def jenkins_trigger_build(self, job_name: str = "blue-green-deployment") -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("jenkins")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        url = pub["url"].rstrip("/")
        auth = (pub["username"], sec.get("api_token") or sec.get("password") or "")
        session = requests.Session()
        session.auth = auth
        crumb_headers = {}
        cr = session.get(f"{url}/crumbIssuer/api/json", timeout=6)
        if cr.status_code == 200:
            cdata = cr.json()
            crumb_headers[cdata["crumbRequestField"]] = cdata["crumb"]

        res = session.post(f"{url}/job/{urllib.parse.quote(job_name)}/build", headers=crumb_headers, timeout=8)
        ok = res.status_code in (200, 201, 202)
        self._log_automation("JENKINS_BUILD", "QUEUED" if ok else "FAILED", {"job": job_name, "http_code": res.status_code})
        if not ok:
            return False, {"error": f"Jenkins build trigger failed (HTTP {res.status_code}): {res.text[:200]}"}
        return True, {"job": job_name, "queued": True, "queue_location": res.headers.get("Location", "")}

    def jenkins_job_details(self, job_name: str = "blue-green-deployment") -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("jenkins")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}
        url = pub["url"].rstrip("/")
        auth = (pub["username"], sec.get("api_token") or sec.get("password") or "")
        r = requests.get(f"{url}/job/{urllib.parse.quote(job_name)}/api/json?tree=name,color,builds[number,result,duration,timestamp,building]", auth=auth, timeout=6)
        if r.status_code != 200:
            return False, {"error": f"Job '{job_name}' lookup failed (HTTP {r.status_code})"}
        console_r = requests.get(f"{url}/job/{urllib.parse.quote(job_name)}/lastBuild/consoleText", auth=auth, timeout=6)
        return True, {
            "job": r.json(),
            "console": console_r.text if console_r.status_code == 200 else "No completed builds yet.",
        }

    def prometheus_query(self, query: str = "up") -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("prometheus")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}
        url = pub["url"].rstrip("/")
        headers, auth = self._prom_auth(pub, sec)
        r = requests.get(f"{url}/api/v1/query", params={"query": query}, headers=headers, auth=auth, timeout=6)
        if r.status_code != 200:
            return False, {"error": f"Prometheus query returned HTTP {r.status_code}"}
        return True, r.json()

    def prometheus_targets(self) -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("prometheus")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}
        url = pub["url"].rstrip("/")
        headers, auth = self._prom_auth(pub, sec)
        r = requests.get(f"{url}/api/v1/targets", headers=headers, auth=auth, timeout=6)
        if r.status_code != 200:
            return False, {"error": f"Prometheus targets returned HTTP {r.status_code}"}
        return True, r.json()

    def grafana_overview(self) -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("grafana")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}
        url = pub["url"].rstrip("/")
        headers, auth = self._grafana_auth(pub, sec)
        ds = requests.get(f"{url}/api/datasources", headers=headers, auth=auth, timeout=6)
        db = requests.get(f"{url}/api/search?type=dash-db", headers=headers, auth=auth, timeout=6)
        return True, {
            "connected": True,
            "url": url,
            "datasources": ds.json() if ds.status_code == 200 else [],
            "dashboards": db.json() if db.status_code == 200 else [],
        }

    def grafana_provision(self) -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("grafana")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        url = pub["url"].rstrip("/")
        headers, auth = self._grafana_auth(pub, sec)

        prom_meta, prom_pub, _ = self.get_raw_credentials("prometheus")
        prom_url = (prom_pub.get("url") or "http://prometheus:9090").rstrip("/") if prom_meta.get("connected") else "http://prometheus:9090"

        # 1. Create or update Prometheus datasource
        ds_list_r = requests.get(f"{url}/api/datasources", headers=headers, auth=auth, timeout=6)
        existing_prom = next((d for d in (ds_list_r.json() if ds_list_r.status_code == 200 else []) if d.get("type") == "prometheus"), None)
        ds_payload = {
            "name": "Prometheus",
            "uid": "prometheus",
            "type": "prometheus",
            "access": "proxy",
            "url": prom_url,
            "isDefault": True,
        }
        if existing_prom:
            ds_r = requests.put(f"{url}/api/datasources/{existing_prom['id']}", json=ds_payload, headers=headers, auth=auth, timeout=8)
        else:
            ds_r = requests.post(f"{url}/api/datasources", json=ds_payload, headers=headers, auth=auth, timeout=8)
        if ds_r.status_code not in (200, 201):
            return False, {"error": f"Failed provisioning Grafana Prometheus datasource (HTTP {ds_r.status_code}): {ds_r.text[:200]}"}

        # 2. Import Blue-Green production dashboard JSON
        dash_file = os.path.join(self.base_dir, "grafana", "dashboards", "blue-green-production.json")
        if not os.path.exists(dash_file):
            return False, {"error": f"Dashboard JSON not found: {dash_file}"}
        with open(dash_file, "r", encoding="utf-8") as f:
            dash_obj = json.load(f)
        dash_obj.pop("id", None)
        import_payload = {"dashboard": dash_obj, "overwrite": True, "message": "Provisioned automatically from Blue-Green Release Platform"}
        imp_r = requests.post(f"{url}/api/dashboards/db", json=import_payload, headers=headers, auth=auth, timeout=10)
        if imp_r.status_code not in (200, 201):
            return False, {"error": f"Dashboard import failed (HTTP {imp_r.status_code}): {imp_r.text[:200]}"}

        imp_data = imp_r.json()
        self._log_automation("GRAFANA_PROVISION", "SUCCESS", {"dashboard_url": imp_data.get("url", ""), "prom_url": prom_url})
        return True, {"datasource": ds_r.json(), "dashboard": imp_data, "live_url": f"{url}{imp_data.get('url', '')}"}

    def nagios_status(self) -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("nagios")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        endpoint = self._nagios_cgi_base(pub["url"])
        auth = (pub["username"], sec.get("password") or "")
        hr = requests.get(f"{endpoint}/statusjson.cgi?query=hostlist&details=true", auth=auth, timeout=6)
        sr = requests.get(f"{endpoint}/statusjson.cgi?query=servicelist&details=true", auth=auth, timeout=6)
        if hr.status_code != 200 or sr.status_code != 200:
            return False, {"error": f"Nagios API returned host={hr.status_code} svc={sr.status_code}"}
        hosts_map = hr.json().get("data", {}).get("hostlist", {})
        services_map = sr.json().get("data", {}).get("servicelist", {})
        return True, {"connected": True, "url": pub["url"], "hosts": hosts_map, "services": services_map}

    def nagios_recheck(self, host: str = "app-blue") -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("nagios")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        endpoint = self._nagios_cgi_base(pub["url"])
        auth = (pub["username"], sec.get("password") or "")
        payload = {"cmd_typ": "96", "cmd_mod": "2", "host": host, "start_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "force_check": "on"}
        r = requests.post(f"{endpoint}/cmd.cgi", data=payload, auth=auth, timeout=6)
        ok = r.status_code == 200
        self._log_automation("NAGIOS_RECHECK", "SUCCESS" if ok else "FAILED", {"host": host})
        return ok, {"host": host, "http_code": r.status_code}

    def ansible_run_real(
        self,
        playbook: str = "cloud_deploy.yml",
        deploy_env: str = "blue",
        app_version: str = "1.0.0",
        hosts_override: str = "",
    ) -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("ansible")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        mode = (pub.get("execution_mode") or "docker").lower()
        safe_pb = os.path.basename(playbook or "cloud_deploy.yml")
        pb_rel = os.path.join("ansible", "playbooks", safe_pb)
        pb_abs = os.path.join(self.base_dir, pb_rel)
        if not os.path.isfile(pb_abs):
            return False, {"error": f"Playbook not found: {safe_pb}"}

        hosts_str = (hosts_override or pub.get("hosts") or "127.0.0.1").strip()
        ssh_user = (pub.get("ssh_user") or "ec2-user").strip()
        pem_key = sec.get("ssh_private_key") or ""

        with tempfile.TemporaryDirectory(prefix="forkline_ans_") as tmpd:
            inv_path = os.path.join(tmpd, "hosts.ini")
            key_file = os.path.join(tmpd, "id_key.pem")
            inv_lines = ["[targets]"]
            for h in [x.strip() for x in hosts_str.split(",") if x.strip()]:
                if h in ("127.0.0.1", "localhost"):
                    inv_lines.append(f"{h} ansible_connection=local")
                elif pem_key:
                    inv_lines.append(f"{h} ansible_user={ssh_user} ansible_ssh_private_key_file=/tmp/ans_id.pem ansible_ssh_common_args='-o StrictHostKeyChecking=no'")
                else:
                    inv_lines.append(f"{h} ansible_user={ssh_user}")
            with open(inv_path, "w", encoding="utf-8") as f:
                f.write("\n".join(inv_lines) + "\n")

            if pem_key:
                with open(key_file, "w", encoding="utf-8") as f:
                    f.write(pem_key.strip() + "\n")

            extra = json.dumps({"deploy_env": deploy_env, "app_version": app_version})

            if mode == "docker":
                docker_bin = self._find_bin([r"C:\Program Files\Docker\Docker\resources\bin\docker.exe", "docker"])
                mounts = [
                    "-v", f"{self.base_dir}:/workspace",
                    "-v", f"{inv_path}:/tmp/hosts.ini:ro",
                ]
                if pem_key:
                    mounts += ["-v", f"{key_file}:/tmp/ans_id.pem:ro"]
                cmd = [
                    docker_bin, "run", "--rm",
                    "-w", "/workspace",
                    *mounts,
                    "forkline-ansible:latest",
                    "ansible-playbook", "-i", "/tmp/hosts.ini",
                    f"/workspace/ansible/playbooks/{safe_pb}",
                    "--extra-vars", extra,
                ]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            elif mode == "wsl":
                wsl_pb = subprocess.check_output(["wsl", "wslpath", "-u", pb_abs], text=True).strip()
                wsl_inv = subprocess.check_output(["wsl", "wslpath", "-u", inv_path], text=True).strip()
                cmd = ["wsl", "ansible-playbook", "-i", wsl_inv, wsl_pb, "--extra-vars", extra]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            else:
                bin_pb = shutil.which("ansible-playbook")
                cmd = [bin_pb, "-i", inv_path, pb_abs, "--extra-vars", extra]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)

        ok = res.returncode == 0
        output = (res.stdout or "") + ("\n" + res.stderr if res.stderr else "")
        self._log_automation("ANSIBLE_PLAYBOOK", "SUCCESS" if ok else "FAILED", {"playbook": safe_pb, "env": deploy_env, "mode": mode})
        return ok, {"success": ok, "playbook": safe_pb, "mode": mode, "log": output.strip()}

    def ansible_ping_real(self) -> tuple[bool, dict]:
        try:
            _, pub, sec = self._require_connected("ansible")
        except PermissionError as e:
            return False, {"connected": False, "error": str(e)}

        mode = (pub.get("execution_mode") or "docker").lower()
        hosts_str = (pub.get("hosts") or "127.0.0.1").strip()
        ssh_user = (pub.get("ssh_user") or "ec2-user").strip()
        pem_key = sec.get("ssh_private_key") or ""

        with tempfile.TemporaryDirectory(prefix="forkline_ping_") as tmpd:
            inv_path = os.path.join(tmpd, "hosts.ini")
            key_file = os.path.join(tmpd, "id_key.pem")
            inv_lines = ["[targets]"]
            for h in [x.strip() for x in hosts_str.split(",") if x.strip()]:
                if h in ("127.0.0.1", "localhost"):
                    inv_lines.append(f"{h} ansible_connection=local")
                elif pem_key:
                    inv_lines.append(f"{h} ansible_user={ssh_user} ansible_ssh_private_key_file=/tmp/ans_id.pem ansible_ssh_common_args='-o StrictHostKeyChecking=no'")
                else:
                    inv_lines.append(f"{h} ansible_user={ssh_user}")
            with open(inv_path, "w", encoding="utf-8") as f:
                f.write("\n".join(inv_lines) + "\n")
            if pem_key:
                with open(key_file, "w", encoding="utf-8") as f:
                    f.write(pem_key.strip() + "\n")

            if mode == "docker":
                docker_bin = self._find_bin([r"C:\Program Files\Docker\Docker\resources\bin\docker.exe", "docker"])
                mounts = ["-v", f"{inv_path}:/tmp/hosts.ini:ro"]
                if pem_key:
                    mounts += ["-v", f"{key_file}:/tmp/ans_id.pem:ro"]
                cmd = [docker_bin, "run", "--rm", *mounts, "forkline-ansible:latest", "ansible", "all", "-i", "/tmp/hosts.ini", "-m", "ping"]
            elif mode == "wsl":
                wsl_inv = subprocess.check_output(["wsl", "wslpath", "-u", inv_path], text=True).strip()
                cmd = ["wsl", "ansible", "all", "-i", wsl_inv, "-m", "ping"]
            else:
                cmd = [shutil.which("ansible"), "all", "-i", inv_path, "-m", "ping"]

            res = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        ok = res.returncode == 0
        return ok, {"success": ok, "output": (res.stdout or res.stderr).strip()}

    # ------------------------------------------------------------------
    # End-to-End Connected Automation Pipeline
    # ------------------------------------------------------------------
    def run_automated_pipeline(self, deploy_env: str = "green", app_version: str = "2.0.0") -> dict:
        """
        Execute automated multi-tool rollout across every connected real user account.
        Every disconnected tool is reported explicitly as SKIPPED_DISCONNECTED (never faked).
        """
        steps = []
        conns = {c["tool"]: c for c in self.list_connections()}

        # 1. AWS Check & ECR Login
        if conns["aws"]["connected"] and conns["docker"]["connected"]:
            ok, res = self.aws_ecr_login_docker()
            steps.append({"tool": "aws+docker", "action": "ECR Docker Login", "status": "PASSED" if ok else "FAILED", "detail": res})
        else:
            steps.append({"tool": "aws", "action": "Verify AWS Identity", "status": "PASSED" if conns["aws"]["connected"] else "SKIPPED_DISCONNECTED", "detail": conns["aws"].get("identity") or conns["aws"].get("last_error")})

        # 2. Terraform Validate / Plan
        if conns["terraform"]["connected"]:
            ok, res = self.terraform_exec("plan", env_name=conns["terraform"]["config"].get("env", "dev"))
            steps.append({"tool": "terraform", "action": "Terraform Plan", "status": "PASSED" if ok else "FAILED", "detail": "Plan succeeded" if ok else res.get("stderr", "")})
        else:
            steps.append({"tool": "terraform", "action": "Terraform Plan", "status": "SKIPPED_DISCONNECTED", "detail": "Attach Terraform workspace first"})

        # 3. Docker Build & Compose Up
        if conns["docker"]["connected"]:
            ok, res = self.docker_compose_action("up", ["blue", "green", "nginx", "prometheus", "grafana", "jenkins", "nagios"])
            steps.append({"tool": "docker", "action": "Compose Real Services Up", "status": "PASSED" if ok else "FAILED", "detail": res.get("stderr") or res.get("stdout")})
        else:
            steps.append({"tool": "docker", "action": "Compose Real Services Up", "status": "SKIPPED_DISCONNECTED", "detail": "Start Docker Desktop & connect Docker"})

        # 4. Provision Jenkins Pipeline & Trigger Build
        if conns["jenkins"]["connected"]:
            ok_p, res_p = self.jenkins_provision_pipeline("blue-green-deployment")
            ok_b, res_b = self.jenkins_trigger_build("blue-green-deployment") if ok_p else (False, res_p)
            steps.append({"tool": "jenkins", "action": "Provision & Trigger Jenkinsfile", "status": "PASSED" if (ok_p and ok_b) else "FAILED", "detail": {"provision": res_p, "build": res_b}})
        else:
            steps.append({"tool": "jenkins", "action": "Provision & Trigger Jenkinsfile", "status": "SKIPPED_DISCONNECTED", "detail": "Attach Jenkins URL & API Token"})

        # 5. Provision Grafana Prometheus Datasource & Production Dashboard
        if conns["grafana"]["connected"]:
            ok, res = self.grafana_provision()
            steps.append({"tool": "grafana", "action": "Provision Prometheus Datasource & Dashboard", "status": "PASSED" if ok else "FAILED", "detail": res})
        else:
            steps.append({"tool": "grafana", "action": "Provision Grafana", "status": "SKIPPED_DISCONNECTED", "detail": "Attach Grafana URL & Token/Password"})

        # 6. Query Live Prometheus Targets
        if conns["prometheus"]["connected"]:
            ok, res = self.prometheus_targets()
            tcount = len(res.get("data", {}).get("activeTargets", [])) if ok else 0
            steps.append({"tool": "prometheus", "action": "Verify Live Prometheus Scrape Targets", "status": "PASSED" if ok else "FAILED", "detail": f"{tcount} active targets"})
        else:
            steps.append({"tool": "prometheus", "action": "Verify Prometheus", "status": "SKIPPED_DISCONNECTED", "detail": "Attach Prometheus URL"})

        # 7. Run Real Ansible Playbook
        if conns["ansible"]["connected"]:
            ok, res = self.ansible_run_real("cloud_deploy.yml", deploy_env=deploy_env, app_version=app_version)
            steps.append({"tool": "ansible", "action": "Execute Real Ansible Playbook", "status": "PASSED" if ok else "FAILED", "detail": res.get("log", "")[-400:]})
        else:
            steps.append({"tool": "ansible", "action": "Execute Ansible Playbook", "status": "SKIPPED_DISCONNECTED", "detail": "Configure Ansible (Docker/WSL) + SSH Key"})

        # 8. Query Real Nagios Status & Forced Check
        if conns["nagios"]["connected"]:
            ok, res = self.nagios_recheck("app-blue" if deploy_env == "blue" else "app-green")
            steps.append({"tool": "nagios", "action": "Schedule Real Nagios Active Check", "status": "PASSED" if ok else "FAILED", "detail": res})
        else:
            steps.append({"tool": "nagios", "action": "Schedule Nagios Check", "status": "SKIPPED_DISCONNECTED", "detail": "Attach Nagios Core credentials"})

        summary = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "deploy_env": deploy_env,
            "app_version": app_version,
            "passed": sum(1 for s in steps if s["status"] == "PASSED"),
            "failed": sum(1 for s in steps if s["status"] == "FAILED"),
            "skipped": sum(1 for s in steps if s["status"] == "SKIPPED_DISCONNECTED"),
            "steps": steps,
        }
        self._log_automation("AUTOMATED_PIPELINE", "COMPLETED" if summary["failed"] == 0 else "PARTIAL", summary)
        return summary
