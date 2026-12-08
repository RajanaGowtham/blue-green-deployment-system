"""
Real Infrastructure-as-Code (Terraform CLI) & Ansible File/CLI Helpers
for the Blue-Green Release Platform. Zero mock execution logic.
"""

import json
import os
import shutil
import subprocess

from real_integrations import ConnectionVault

ALLOWED_TF_ENVS = ("dev", "prod", "bootstrap")


def _find_terraform_bin() -> str | None:
    for path in (r"C:\Terraform\terraform.exe", shutil.which("terraform")):
        if path and os.path.exists(path):
            return path
    return None


def _resolve_tf_dir(base_dir: str, env: str) -> tuple[str, str | None]:
    env_clean = (env or "dev").strip().lower()
    if env_clean not in ALLOWED_TF_ENVS:
        return "", f"Unsupported Terraform environment '{env}'. Allowed: {', '.join(ALLOWED_TF_ENVS)}"
    if env_clean == "bootstrap":
        tf_dir = os.path.join(base_dir, "terraform", "bootstrap")
    else:
        tf_dir = os.path.join(base_dir, "terraform", "environments", env_clean)
    if not os.path.isdir(tf_dir):
        return "", f"Terraform directory not found: {tf_dir}"
    return tf_dir, None


def get_terraform_info(base_dir: str, env: str = "dev") -> dict:
    tf_bin = _find_terraform_bin()
    tf_dir, err = _resolve_tf_dir(base_dir, env)

    version_str = "unavailable"
    if tf_bin:
        try:
            res = subprocess.run([tf_bin, "version", "-json"], capture_output=True, text=True, timeout=5)
            if res.returncode == 0 and res.stdout:
                version_str = json.loads(res.stdout).get("terraform_version", "installed")
        except Exception:
            version_str = "installed"

    tfvars_text = ""
    if tf_dir:
        for fname in ("terraform.tfvars", "terraform.tfvars.example"):
            fpath = os.path.join(tf_dir, fname)
            if os.path.exists(fpath):
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    tfvars_text = f.read().strip()
                break

    modules_dir = os.path.join(base_dir, "terraform", "modules")
    modules = sorted(d for d in os.listdir(modules_dir) if os.path.isdir(os.path.join(modules_dir, d))) if os.path.isdir(modules_dir) else []

    initialized = bool(tf_dir and os.path.isdir(os.path.join(tf_dir, ".terraform")))
    has_state = bool(tf_dir and os.path.exists(os.path.join(tf_dir, "terraform.tfstate")))

    return {
        "available": tf_bin is not None,
        "cli_path": tf_bin or "not found",
        "version": version_str,
        "active_env": env if not err else "dev",
        "environments": list(ALLOWED_TF_ENVS),
        "workspace_path": tf_dir,
        "initialized": initialized,
        "has_state": has_state,
        "modules": modules,
        "tfvars": tfvars_text,
        "error": err,
    }


def get_terraform_resources(base_dir: str, env: str = "dev") -> dict:
    tf_dir, err = _resolve_tf_dir(base_dir, env)
    if err:
        return {"success": False, "env": env, "total": 0, "resources": [], "error": err}

    state_file = os.path.join(tf_dir, "terraform.tfstate")
    if not os.path.exists(state_file):
        return {"success": True, "env": env, "total": 0, "resources": [], "note": "No local terraform.tfstate in this environment."}

    try:
        with open(state_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        resources = []
        for r in data.get("resources", []):
            instances = r.get("instances", [])
            attrs = instances[0].get("attributes", {}) if instances else {}
            resources.append(
                {
                    "module": r.get("module", "root"),
                    "type": r.get("type", ""),
                    "name": r.get("name", ""),
                    "provider": r.get("provider", ""),
                    "id": attrs.get("id", "managed"),
                    "arn": attrs.get("arn", ""),
                    "mode": r.get("mode", "managed"),
                }
            )
        return {"success": True, "env": env, "total": len(resources), "resources": resources}
    except Exception as exc:
        return {"success": False, "env": env, "total": 0, "resources": [], "error": str(exc)}


def get_ansible_overview(base_dir: str) -> dict:
    playbooks_dir = os.path.join(base_dir, "ansible", "playbooks")
    playbooks = []
    if os.path.isdir(playbooks_dir):
        for fname in sorted(os.listdir(playbooks_dir)):
            if fname.endswith((".yml", ".yaml")):
                fpath = os.path.join(playbooks_dir, fname)
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                title = next((ln.replace("- name:", "").strip() for ln in content.splitlines() if ln.strip().startswith("- name:")), fname)
                playbooks.append({"id": fname, "filename": fname, "name": title, "path": fpath, "size": os.path.getsize(fpath)})

    roles_dir = os.path.join(base_dir, "ansible", "roles")
    roles = sorted(d for d in os.listdir(roles_dir) if os.path.isdir(os.path.join(roles_dir, d))) if os.path.isdir(roles_dir) else []

    cfg_path = os.path.join(base_dir, "ansible", "ansible.cfg")
    cfg_content = ""
    if os.path.isfile(cfg_path):
        with open(cfg_path, "r", encoding="utf-8", errors="ignore") as f:
            cfg_content = f.read()

    hosts_path = os.path.join(base_dir, "ansible", "inventories", "hosts.ini")
    hosts_ini = ""
    if os.path.isfile(hosts_path):
        with open(hosts_path, "r", encoding="utf-8", errors="ignore") as f:
            hosts_ini = f.read()

    return {
        "playbooks": playbooks,
        "roles": roles,
        "config": {"path": cfg_path, "content": cfg_content},
        "inventory": hosts_ini,
    }


def get_ansible_playbook_content(base_dir: str, filename: str) -> tuple[bool, dict]:
    playbooks_dir = os.path.abspath(os.path.join(base_dir, "ansible", "playbooks"))
    target_path = os.path.abspath(os.path.join(playbooks_dir, os.path.basename(filename or "cloud_deploy.yml")))
    if not target_path.startswith(playbooks_dir) or not os.path.isfile(target_path):
        return False, {"error": f"Playbook not found: {filename}"}
    with open(target_path, "r", encoding="utf-8", errors="ignore") as f:
        return True, {"filename": os.path.basename(target_path), "path": target_path, "content": f.read()}


def run_terraform_exec(vault: ConnectionVault, action: str, env: str = "dev", confirm_apply: bool = False) -> tuple[bool, dict]:
    return vault.terraform_exec(action, env_name=env, confirm_apply=confirm_apply)
