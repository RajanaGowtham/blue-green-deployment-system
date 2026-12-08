"""
Real Ansible Playbook & Inventory Engine.

Reads real Ansible inventories, playbooks, and ansible.cfg from ansible/,
and executes ad-hoc ping & playbooks ONLY via real ansible / ansible-playbook
(Docker Linux runner, WSL2, or host CLI via ConnectionVault — zero simulation).
"""

import os

from real_integrations import ConnectionVault

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ANSIBLE_DIR = os.path.join(BASE_DIR, "ansible")
PLAYBOOKS_DIR = os.path.join(ANSIBLE_DIR, "playbooks")


def get_playbooks():
    """List real YAML playbooks under ansible/playbooks/."""
    playbooks = []
    if os.path.exists(PLAYBOOKS_DIR):
        for f in sorted(os.listdir(PLAYBOOKS_DIR)):
            if f.endswith(".yml") or f.endswith(".yaml"):
                path = os.path.join(PLAYBOOKS_DIR, f)
                with open(path, "r", encoding="utf-8") as file:
                    content = file.read()
                name = f
                for line in content.splitlines():
                    if line.strip().startswith("- name:"):
                        name = line.replace("- name:", "").strip()
                        break
                playbooks.append(
                    {
                        "id": f,
                        "filename": f,
                        "name": name,
                        "path": path,
                        "size": os.path.getsize(path),
                    }
                )
    return playbooks


def get_inventory():
    """Parse ansible/inventories/hosts.ini and connected hosts cleanly."""
    hosts_path = os.path.join(ANSIBLE_DIR, "inventories", "hosts.ini")
    groups = {}
    current_group = "ungrouped"
    vars_section = False

    if os.path.exists(hosts_path):
        with open(hosts_path, "r", encoding="utf-8") as file:
            for line in file:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    sec_name = line[1:-1]
                    if sec_name.endswith(":vars"):
                        vars_section = True
                        current_group = sec_name.split(":")[0]
                    else:
                        vars_section = False
                        current_group = sec_name
                        groups.setdefault(current_group, {"hosts": [], "vars": {}})
                    continue
                if vars_section:
                    if "=" in line:
                        k, v = line.split("=", 1)
                        groups.setdefault(current_group, {"hosts": [], "vars": {}})["vars"][k.strip()] = v.strip()
                else:
                    parts = line.split()
                    host_name = parts[0]
                    host_vars = {}
                    for p in parts[1:]:
                        if "=" in p:
                            k, v = p.split("=", 1)
                            host_vars[k] = v
                    groups.setdefault(current_group, {"hosts": [], "vars": {}})["hosts"].append(
                        {"name": host_name, "vars": host_vars}
                    )
    return groups


def get_config():
    """Read ansible.cfg from disk."""
    cfg_path = os.path.join(ANSIBLE_DIR, "ansible.cfg")
    if os.path.exists(cfg_path):
        with open(cfg_path, "r", encoding="utf-8") as f:
            return {"path": cfg_path, "content": f.read()}
    return {"path": cfg_path, "content": "# ansible.cfg not found"}


def ping_hosts(vault: ConnectionVault | None = None):
    v = vault or ConnectionVault(BASE_DIR)
    ok, res = v.ansible_ping_real()
    return {"connected": res.get("connected", ok), "success": ok, **res}


def run_playbook(playbook_name="cloud_deploy.yml", extra_vars=None, vault: ConnectionVault | None = None):
    extra_vars = extra_vars or {}
    v = vault or ConnectionVault(BASE_DIR)
    ok, res = v.ansible_run_real(
        playbook=playbook_name,
        deploy_env=extra_vars.get("deploy_env", "blue"),
        app_version=extra_vars.get("app_version", "1.0.0"),
        hosts_override=extra_vars.get("hosts", ""),
    )
    return ok, res.get("log") or res.get("error", "")
