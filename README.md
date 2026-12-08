# Blue-Green Deployment System & DevOps Control Plane

Zero-downtime Blue-Green Release Platform featuring dual Flask microservice clusters, weighted canary routing, automated 5-endpoint smoke gates, auto-rollback circuit breaker, encrypted DevOps tool connection vault, and full Infrastructure-as-Code / Observability integrations.

---

## Architecture

- **Microservice Clusters (`app/`):** Flask production services running Blue (`:8001`) and Green (`:8002`) with `/health`, `/version`, `/metrics` (Prometheus), `/api/status`, and fault/latency simulation controls.
- **Release Control Plane & Weighted Router (`dashboard/`):**
  - Control Console on `:8090` (Liquid Glass UI + APIs)
  - Weighted Canary Router on `:8095` splitting traffic smoothly (`0–100%`) across Blue and Green with automatic circuit-breaker rollback on repeated health failures.
- **Real DevOps Integrations (`real_integrations.py`, `docker_manager.py`, `ansible_runner.py`):**
  - Encrypted account/token vault (`ConnectionVault` in local SQLite with `.vault.key`) connecting directly to **AWS**, **Terraform**, **Docker**, **Jenkins**, **Prometheus**, **Grafana**, **Nagios**, and **Ansible** — failing closed (`HTTP 412`) without mocks when disconnected.
- **DevOps Stack & IaC:**
  - **Terraform (`terraform/`):** Modular AWS VPC, Security Groups, IAM roles/instance profiles, ECR, and EC2 provisioning.
  - **Ansible (`ansible/`):** Roles (`common`, `docker`, `nginx`) and playbooks (`site.yml`, `cloud_deploy.yml`) plus containerized runner (`docker/Dockerfile.ansible`).
  - **Docker & Nginx (`docker/`, `docker-compose.yml`, `nginx/`):** Multi-service Compose orchestration for `blue`, `green`, `nginx`, `prometheus`, `grafana`, `jenkins`, `nagios`, `ansible`, and `release-platform`.
  - **Observability & Alerting (`prometheus/`, `grafana/`, `nagios/`):** Scrape targets, Alertmanager config, recording/alert rules, Grafana provisioned datasource + `blue-green-production.json` dashboard, and Nagios Core HTTP checks.
  - **CI/CD & Scripts (`Jenkinsfile`, `jenkins-job-config.xml`, `.github/workflows/ci-cd-pipeline.yml`, `scripts/`):** Declarative Jenkins pipeline, GitHub Actions validation/ECR workflow, smoke tests, health checks, and traffic switch/rollback scripts.

---

## Quick Start

### 1. Local Python Control Plane
```bash
pip install -r requirements.txt
pip install pytest

# Terminal 1: Start Blue (:8001), Green (:8002), and Ingress (:80)
python devops_stack.py

# Terminal 2: Start Release Console (:8090) and Weighted Router (:8095)
python dashboard/app.py
```

Open `http://localhost:8090/` for the Release Platform Console and `http://localhost:8095/` for the Weighted Router.

### 2. Full DevOps Container Stack (Docker Desktop Required)
```bash
docker compose up -d
```

Starts `blue`, `green`, `nginx`, `prometheus` (`:9090`), `grafana` (`:3000`), `jenkins` (`:8085`), and `nagios` (`:8089`).

### 3. Automated Tests
```bash
pytest tests -v
```
