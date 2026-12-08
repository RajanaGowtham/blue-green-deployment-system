/* Blue-Green Release Platform — Minimal Control Plane Script */

const VIEW_TITLES = {
  overview: "Overview",
  deploy: "Deploy & Smoke Gate",
  traffic: "Traffic & Load Burst",
  toolchain: "Docker, Jenkins & Observability",
  clusters: "Clusters & Faults",
  terraform: "Terraform IaC",
  ansible: "Ansible Automation",
  infra: "Nginx, Metrics & Health",
  audit: "Audit History",
};

let currentView = "overview";
let toastTimer = null;
let rolloutPollTimer = null;
let cachedTfResources = [];

function toggleSidebar() {
  document.getElementById("sidenav").classList.toggle("open");
}

function switchView(view) {
  currentView = view;
  document.querySelectorAll(".view-panel").forEach((p) => p.classList.remove("active"));
  const target = document.getElementById(`view-${view}`);
  if (target) target.classList.add("active");

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === view);
  });
  document.getElementById("header-view-title").textContent = VIEW_TITLES[view] || "Overview";
  document.getElementById("sidenav").classList.remove("open");

  if (view === "infra") {
    loadInfraPanel();
    loadMetrics("blue");
  } else if (view === "audit") {
    loadAuditHistory();
  } else if (view === "terraform") {
    loadTerraform();
  } else if (view === "ansible") {
    loadAnsible();
  } else if (view === "toolchain") {
    loadToolchainPanels();
  }
}

function showToast(msg, isErr = false) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.style.borderColor = isErr ? "rgba(239,68,68,0.65)" : "rgba(52,211,153,0.6)";
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3400);
}

function updateSliderPreview(val) {
  const bw = Number(val);
  document.getElementById("slider-readout").textContent = `Blue ${bw}% / Green ${100 - bw}%`;
}

async function applyTrafficSplit(blueWeight, reason = "Traffic update") {
  const res = await fetch("/api/split", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ blue_weight: Number(blueWeight), reason }),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast(data.error || "Cutover blocked by health guard", true);
  } else {
    showToast(`Traffic routed -> Blue ${data.blue_weight}% / Green ${data.green_weight}%`);
  }
  await fetchOverview();
}

async function triggerFault(target, action, latencyMs = 350) {
  const res = await fetch("/api/fault", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target, action, latency_ms: latencyMs }),
  });
  const data = await res.json();
  showToast(data.message || `${action} on ${target.toUpperCase()}`, !res.ok);
  await fetchOverview();
}

async function runSmoke(target) {
  showToast(`Running 5-point smoke check on ${target.toUpperCase()}...`);
  const res = await fetch("/api/smoke-test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target }),
  });
  const data = await res.json();
  renderSmokeResults(data);
  showToast(
    data.passed ? `Smoke PASSED on ${target.toUpperCase()} (${data.total_latency_ms}ms)` : `Smoke FAILED on ${target.toUpperCase()}`,
    !data.passed
  );
  await fetchOverview();
}

async function runLoadBurst(count) {
  const res = await fetch("/api/load-test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ count }),
  });
  const data = await res.json();
  renderLoadSummary(data);
  showToast(`Burst done: Blue=${data.blue_hits}, Green=${data.green_hits}, OK=${data.success_2xx}`);
  await fetchOverview();
}

async function stageRelease(autoPromote = false) {
  const target = document.getElementById("deploy-target").value;
  const version = document.getElementById("deploy-version").value.trim() || "2.1.0";
  const git_commit = document.getElementById("deploy-commit").value.trim();
  const canary_pct = Number(document.getElementById("deploy-canary-pct").value || 25);

  const res = await fetch("/api/deploy", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target, version, git_commit, canary_pct, auto_promote: autoPromote }),
  });
  const data = await res.json();
  if (data.smoke) renderSmokeResults(data.smoke);
  if (!res.ok) {
    showToast(data.error || "Deployment blocked", true);
  } else {
    showToast(`Deployed v${data.version} onto ${target.toUpperCase()}`);
  }
  await fetchOverview();
}

async function startProgressiveRollout() {
  const target = document.getElementById("deploy-target").value;
  const version = document.getElementById("deploy-version").value.trim() || "2.2.0";
  const git_commit = document.getElementById("deploy-commit").value.trim();

  const res = await fetch("/api/progressive-rollout", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target, version, git_commit, step_delay_s: 1.5 }),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast(data.error || "Rollout busy", true);
    return;
  }
  showToast(`Started progressive rollout v${version} -> ${target.toUpperCase()}`);
  clearInterval(rolloutPollTimer);
  rolloutPollTimer = setInterval(pollRolloutStatus, 700);
  pollRolloutStatus();
}

async function pollRolloutStatus() {
  const res = await fetch("/api/rollout-status");
  const st = await res.json();
  document.getElementById("rollout-phase").textContent = `${st.phase} (${st.result || "running"})`;
  const list = document.getElementById("rollout-steps");
  if (list && st.steps) {
    list.innerHTML = st.steps
      .map((s) => `<div class="list-row">
        <span><strong>${s.step}</strong> <span class="mono" style="color:var(--text-muted);margin-left:6px;">${s.detail || ""}</span></span>
        <span class="badge ${s.passed ? "badge--ok" : "badge--bad"}">${s.passed ? "PASS" : "FAIL"}</span>
      </div>`)
      .join("");
  }
  if (!st.active && rolloutPollTimer) {
    clearInterval(rolloutPollTimer);
    rolloutPollTimer = null;
    await fetchOverview();
  }
}

async function triggerEmergencyRollback() {
  const res = await fetch("/api/rollback", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason: "Manual emergency rollback" }),
  });
  const data = await res.json();
  showToast(`Emergency rollback -> 100% ${data.rolled_back_to.toUpperCase()}`);
  await fetchOverview();
}

async function toggleCircuitBreaker(enabled) {
  const res = await fetch("/api/circuit-breaker", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled }),
  });
  const data = await res.json();
  showToast(`Auto-Rollback ${data.auto_rollback ? "ENABLED" : "PAUSED"}`);
}

async function refreshLivePreview() {
  const frame = document.getElementById("live-preview-frame");
  if (frame) frame.src = `/live?t=${Date.now()}`;
  const res = await fetch(`/live/health?t=${Date.now()}`);
  const tgt = res.headers.get("X-Release-Target") || "unknown";
  const ms = res.headers.get("X-Proxy-Latency-Ms") || "0";
  document.getElementById("preview-meta").textContent = `Served by ${tgt.toUpperCase()} (HTTP ${res.status}, ${ms}ms)`;
}

async function loadInfraPanel() {
  const [ngRes, hpRes] = await Promise.all([fetch("/api/nginx"), fetch("/api/health")]);
  const ng = await ngRes.json();
  const hp = await hpRes.json();

  const ingressInfo = ng.ingress_live && ng.ingress_live.reachable ? ng.ingress_live.status_text : "Ingress offline";
  document.getElementById("nginx-conf-view").textContent =
    `Active Upstream: ${ng.active_upstream.toUpperCase()}\nFile: ${ng.upstream_conf_path}\n\n${ng.upstream_conf}\n\n--- Port 80 Ingress Status ---\n${ingressInfo}`;

  document.getElementById("backend-health-list").innerHTML = (hp.services || [])
    .map((s) => `<div class="list-row">
      <div><strong>${s.name}</strong><div class="mono" style="font-size:0.71rem;color:var(--text-muted);">${s.detail}</div></div>
      <span class="badge ${s.healthy ? "badge--ok" : "badge--bad"}">${s.healthy ? "UP" : "DOWN"}</span>
    </div>`)
    .join("");
}

async function syncNginx(target) {
  const res = await fetch("/api/nginx/sync", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target }),
  });
  showToast(`Nginx upstream-active.conf synced to ${target.toUpperCase()}`, !res.ok);
  await loadInfraPanel();
}

async function loadMetrics(target) {
  const res = await fetch(`/api/metrics-raw?target=${target}`);
  const data = await res.json();
  const el = document.getElementById("prom-samples-list");
  if (!el) return;
  el.innerHTML = (data.samples || [])
    .map((s) => `<div class="list-row">
      <span class="mono" style="font-size:0.75rem;">${s.metric}</span>
      <span class="mono badge ${target === "blue" ? "badge--blue" : "badge--ok"}">${s.value}</span>
    </div>`)
    .join("");
}

async function loadAuditHistory() {
  const evFilter = document.getElementById("audit-filter")?.value || "ALL";
  const res = await fetch(`/api/history?event_type=${encodeURIComponent(evFilter)}&limit=50`);
  const data = await res.json();
  renderAuditRows("audit-list", data.events || []);
}

async function clearAuditHistory() {
  await fetch("/api/history", { method: "DELETE" });
  showToast("Audit history reset");
  await loadAuditHistory();
  await fetchOverview();
}

// ---------------- Terraform IaC ----------------
async function loadTerraform() {
  const env = document.getElementById("tf-env")?.value || "dev";
  const [infoRes, outRes, resRes] = await Promise.all([
    fetch(`/api/terraform/info?env=${encodeURIComponent(env)}`),
    fetch(`/api/terraform/outputs?env=${encodeURIComponent(env)}`),
    fetch(`/api/terraform/resources?env=${encodeURIComponent(env)}`),
  ]);

  const info = await infoRes.json();
  document.getElementById("tf-version").textContent = `v${info.version || "—"}`;
  document.getElementById("tf-init").textContent = info.initialized ? "READY" : "UNINIT";
  document.getElementById("tf-modules").textContent = (info.modules || []).length;
  document.getElementById("tf-vars-view").textContent = info.tfvars || "# No terraform.tfvars in this workspace";

  const outData = await outRes.json();
  const outputsEl = document.getElementById("tf-outputs-list");
  const outputs = outData.outputs || {};
  const keys = Object.keys(outputs);
  outputsEl.innerHTML = keys.length
    ? keys
        .map((k) => {
          const val = outputs[k]?.value ?? "";
          const formatted = typeof val === "object" ? JSON.stringify(val) : String(val);
          return `<div class="list-row"><strong class="mono">${k}</strong><span class="mono" style="color:var(--blue-bright);word-break:break-all;text-align:right;">${formatted}</span></div>`;
        })
        .join("")
    : `<div class="list-row">${outData.error || "No outputs in selected environment."}</div>`;

  const resData = await resRes.json();
  cachedTfResources = resData.resources || [];
  document.getElementById("tf-res-count").textContent = resData.total ?? 0;
  filterTfResources();
}

function filterTfResources() {
  const q = (document.getElementById("tf-res-filter")?.value || "").trim().toLowerCase();
  const filtered = cachedTfResources.filter(
    (r) => !q || `${r.module} ${r.type} ${r.name} ${r.id}`.toLowerCase().includes(q)
  );
  const el = document.getElementById("tf-resources-list");
  if (!el) return;
  el.innerHTML = filtered.length
    ? filtered
        .map(
          (r) => `<div class="list-row">
            <div><strong class="mono">${r.type}.${r.name}</strong><div class="mono" style="font-size:0.7rem;color:var(--text-muted);">${r.module}</div></div>
            <span class="badge badge--blue mono">${r.id}</span>
          </div>`
        )
        .join("")
    : '<div class="list-row">No matching resources in terraform.tfstate.</div>';
}

async function runTerraformValidate() {
  const env = document.getElementById("tf-env")?.value || "dev";
  document.getElementById("tf-console").textContent = `Running: terraform validate -json (${env})...`;
  const res = await fetch(`/api/terraform/validate?env=${encodeURIComponent(env)}`);
  const data = await res.json();
  document.getElementById("tf-console").textContent = JSON.stringify(data, null, 2);
  showToast(data.valid ? `Terraform (${env}) configuration VALID` : (data.error || `Terraform (${env}) validation error`), !data.valid);
  await fetchOverview();
}

async function runTerraformPlan() {
  const env = document.getElementById("tf-env")?.value || "dev";
  document.getElementById("tf-console").textContent = `Running: terraform plan -no-color -refresh=false (${env})...`;
  showToast(`Executing terraform plan (${env})...`);
  const res = await fetch("/api/terraform/plan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ env }),
  });
  const data = await res.json();
  document.getElementById("tf-console").textContent = data.stdout || data.stderr || data.error || "Done";
  showToast(data.success ? `Terraform plan (${env}) succeeded` : (data.error || `Terraform plan (${env}) failed`), !data.success);
  await fetchOverview();
}

// ---------------- Tool Connections & Real Toolchain ----------------
const TOOL_FIELD_SPECS = {
  aws: [
    { key: "auth_mode", label: "Auth Mode", type: "select", options: ["keys", "profile"] },
    { key: "region", label: "AWS Region", placeholder: "us-east-1" },
    { key: "access_key_id", label: "Access Key ID", placeholder: "AKIA..." },
    { key: "secret_access_key", label: "Secret Access Key", type: "password", placeholder: "********" },
    { key: "profile", label: "CLI Profile (if profile mode)", placeholder: "default" },
  ],
  terraform: [
    { key: "env", label: "Workspace", type: "select", options: ["dev", "prod", "bootstrap"] },
    { key: "tf_cloud_token", label: "TF Cloud Token (optional)", type: "password", placeholder: "Optional API token" },
  ],
  docker: [
    { key: "host", label: "DOCKER_HOST (blank=local)", placeholder: "e.g. tcp://127.0.0.1:2375" },
    { key: "registry", label: "Registry URL", placeholder: "https://index.docker.io/v1/" },
    { key: "username", label: "Registry Username", placeholder: "optional docker hub user" },
    { key: "password", label: "Registry Token/Password", type: "password", placeholder: "********" },
  ],
  jenkins: [
    { key: "url", label: "Jenkins URL", placeholder: "http://127.0.0.1:8085" },
    { key: "username", label: "Username", placeholder: "admin" },
    { key: "api_token", label: "API Token / Password", type: "password", placeholder: "Jenkins API token" },
  ],
  prometheus: [
    { key: "url", label: "Prometheus URL", placeholder: "http://127.0.0.1:9090" },
    { key: "auth_type", label: "Auth", type: "select", options: ["none", "basic", "bearer"] },
    { key: "username", label: "Username (if basic)", placeholder: "" },
    { key: "token", label: "Bearer Token / Password", type: "password", placeholder: "optional" },
  ],
  grafana: [
    { key: "url", label: "Grafana URL", placeholder: "http://127.0.0.1:3000" },
    { key: "auth_type", label: "Auth", type: "select", options: ["basic", "token"] },
    { key: "username", label: "Username (if basic)", placeholder: "admin" },
    { key: "password", label: "Password or Service Token", type: "password", placeholder: "admin123 or glsa_..." },
  ],
  nagios: [
    { key: "url", label: "Nagios Core URL", placeholder: "http://127.0.0.1:8089" },
    { key: "username", label: "Username", placeholder: "nagiosadmin" },
    { key: "password", label: "Password", type: "password", placeholder: "nagios" },
  ],
  ansible: [
    { key: "execution_mode", label: "Control Node", type: "select", options: ["docker", "wsl", "local"] },
    { key: "ssh_user", label: "SSH User", placeholder: "ec2-user" },
    { key: "hosts", label: "Target Hosts (CSV)", placeholder: "127.0.0.1 or EC2 IPs" },
    { key: "ssh_private_key", label: "SSH Private Key (.pem)", type: "password", placeholder: "-----BEGIN RSA PRIVATE KEY-----" },
  ],
};

async function loadConnections() {
  const res = await fetch("/api/connections");
  const data = await res.json();
  const grid = document.getElementById("connections-grid");
  if (!grid) return;

  grid.innerHTML = (data.connections || [])
    .map((c) => {
      const fields = TOOL_FIELD_SPECS[c.tool] || [];
      const inputsHtml = fields
        .map((f) => {
          const val = c.config?.[f.key] ?? "";
          const hasSec = c.has_secrets?.[f.key];
          if (f.type === "select") {
            const opts = f.options.map((o) => `<option value="${o}" ${String(val) === o ? "selected" : ""}>${o}</option>`).join("");
            return `<div class="field"><label>${f.label}</label><select id="conn-${c.tool}-${f.key}" class="select">${opts}</select></div>`;
          }
          return `<div class="field"><label>${f.label}${hasSec ? " (saved)" : ""}</label><input id="conn-${c.tool}-${f.key}" class="input" type="${f.type || "text"}" value="${f.type === "password" ? "" : val}" placeholder="${hasSec ? "Saved (leave blank to keep)" : (f.placeholder || "")}"></div>`;
        })
        .join("");

      return `<article class="card ${c.connected ? "card--green" : ""}">
        <div class="card-head">
          <div>
            <h3 class="card-title">${c.tool.toUpperCase()} Account</h3>
            <p class="card-desc mono">${c.connected ? (c.identity || "Verified") : (c.last_error || "Not connected")}</p>
          </div>
          <span class="badge ${c.connected ? "badge--ok" : "badge--bad"}">${c.connected ? "CONNECTED" : "OFFLINE"}</span>
        </div>
        <div class="form-grid">${inputsHtml}</div>
        <div class="btn-row">
          <button class="btn btn--green btn--sm" onclick="connectTool('${c.tool}')">Verify &amp; Connect</button>
          <button class="btn btn--danger btn--sm" onclick="disconnectTool('${c.tool}')">Disconnect</button>
        </div>
      </article>`;
    })
    .join("");
}

async function connectTool(tool) {
  const fields = TOOL_FIELD_SPECS[tool] || [];
  const payload = {};
  fields.forEach((f) => {
    const el = document.getElementById(`conn-${tool}-${f.key}`);
    if (el && el.value !== "") payload[f.key] = el.value;
  });
  showToast(`Verifying real ${tool.toUpperCase()} credentials...`);
  const res = await fetch(`/api/connections/${tool}/connect`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  showToast(data.connected ? `${tool.toUpperCase()} connected: ${data.identity}` : (data.last_error || data.error || "Connection failed"), !res.ok);
  await loadConnections();
}

async function disconnectTool(tool) {
  await fetch(`/api/connections/${tool}`, { method: "DELETE" });
  showToast(`Disconnected ${tool.toUpperCase()}`);
  await loadConnections();
}

async function runAutomatedPipeline() {
  showToast("Running automated pipeline across connected accounts...");
  const res = await fetch("/api/connections/automate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ deploy_env: "green", app_version: "2.0.0" }),
  });
  const data = await res.json();
  const out = document.getElementById("automate-output");
  if (out) {
    out.innerHTML = (data.steps || [])
      .map((s) => `<div class="list-row">
        <div><strong>${s.tool.toUpperCase()} — ${s.action}</strong><div class="mono" style="font-size:0.72rem;color:var(--text-muted);">${typeof s.detail === "string" ? s.detail : JSON.stringify(s.detail)}</div></div>
        <span class="badge ${s.status === "PASSED" ? "badge--ok" : s.status === "SKIPPED_DISCONNECTED" ? "badge--blue" : "badge--bad"}">${s.status}</span>
      </div>`)
      .join("");
  }
  showToast(`Pipeline: ${data.passed} passed, ${data.failed} failed, ${data.skipped} skipped`);
}

async function startDockerDesktop() {
  const res = await fetch("/api/docker/start-desktop", { method: "POST" });
  const data = await res.json();
  showToast(data.message || data.error, !res.ok);
}

async function runDockerCompose(action) {
  showToast(`Running docker compose ${action}...`);
  const res = await fetch("/api/docker/compose", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action }),
  });
  const data = await res.json();
  showToast(res.ok ? `docker compose ${action} completed` : (data.error || data.stderr || "Compose failed"), !res.ok);
  if (currentView === "toolchain") await loadDockerContainers();
}

async function loadToolchainPanels() {
  await Promise.all([loadDockerContainers(), loadAwsOverview(), loadJenkinsStatus(), loadNagiosReal(), loadRealPromTargets()]);
}

async function loadDockerContainers() {
  const res = await fetch("/api/docker/containers");
  const data = await res.json();
  const list = document.getElementById("docker-containers-list");
  if (!list) return;
  if (!data.online) {
    list.innerHTML = `<div class="list-row"><span>${data.error || "Docker daemon offline"}</span><span class="badge badge--bad">OFFLINE</span></div>`;
    return;
  }
  list.innerHTML = (data.containers || []).length
    ? data.containers.map((c) => `<div class="list-row">
        <div><strong>${c.name}</strong> <span class="mono" style="color:var(--text-muted);">${c.image}</span><div class="mono" style="font-size:0.7rem;color:var(--text-dim);">${c.state} | CPU ${c.cpu_usage} | Mem ${c.mem_usage}</div></div>
        <div class="btn-row">
          <button class="btn btn--sm" onclick="dockerContainerLogs('${c.name}')">Logs</button>
          <button class="btn btn--green btn--sm" onclick="dockerContainerAct('${c.name}','restart')">Restart</button>
        </div>
      </div>`).join("")
    : '<div class="list-row">No containers found. Click Compose Up to launch real services.</div>';
}

async function dockerContainerAct(container, action) {
  const res = await fetch("/api/docker/action", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ container, action }) });
  const data = await res.json();
  showToast(data.message || data.error, !res.ok);
  await loadDockerContainers();
}

async function dockerContainerLogs(container) {
  const res = await fetch(`/api/docker/logs?container=${encodeURIComponent(container)}&tail=80`);
  const data = await res.json();
  document.getElementById("docker-logs-view").textContent = data.logs || data.error || "";
}

async function loadAwsOverview() {
  const res = await fetch("/api/aws/overview");
  const data = await res.json();
  document.getElementById("aws-overview-view").textContent = JSON.stringify(data, null, 2);
}

async function runAwsEcrLogin() {
  const res = await fetch("/api/aws/ecr-login", { method: "POST" });
  const data = await res.json();
  showToast(res.ok ? `ECR authenticated: ${data.registry}` : (data.error || "ECR login failed"), !res.ok);
  document.getElementById("aws-overview-view").textContent = JSON.stringify(data, null, 2);
}

async function loadJenkinsStatus() {
  const res = await fetch("/api/jenkins/jobs");
  const data = await res.json();
  document.getElementById("jenkins-view").textContent = JSON.stringify(data, null, 2);
}

async function provisionJenkinsJob() {
  const res = await fetch("/api/jenkins/provision", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ job: "blue-green-deployment" }) });
  const data = await res.json();
  showToast(res.ok ? `Jenkins job ${data.action}: ${data.job}` : (data.error || "Provision failed"), !res.ok);
  document.getElementById("jenkins-view").textContent = JSON.stringify(data, null, 2);
}

async function triggerJenkinsBuild() {
  const res = await fetch("/api/jenkins/build", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ job: "blue-green-deployment" }) });
  const data = await res.json();
  showToast(res.ok ? `Triggered Jenkins build` : (data.error || "Trigger failed"), !res.ok);
  await loadJenkinsStatus();
}

async function provisionGrafanaDashboard() {
  const res = await fetch("/api/grafana/provision", { method: "POST" });
  const data = await res.json();
  showToast(res.ok ? `Grafana dashboard provisioned` : (data.error || "Grafana failed"), !res.ok);
  document.getElementById("graf-nag-view").textContent = JSON.stringify(data, null, 2);
}

async function loadNagiosReal() {
  const res = await fetch("/api/nagios/status");
  const data = await res.json();
  document.getElementById("graf-nag-view").textContent = JSON.stringify(data, null, 2);
}

async function recheckNagiosHost() {
  const res = await fetch("/api/nagios/recheck", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ host: "app-blue" }) });
  const data = await res.json();
  showToast(res.ok ? "Nagios check scheduled" : (data.error || "Nagios error"), !res.ok);
  await loadNagiosReal();
}

async function runRealPromQL() {
  const q = document.getElementById("promql-input")?.value || "up";
  const res = await fetch(`/api/prometheus/query?query=${encodeURIComponent(q)}`);
  const data = await res.json();
  document.getElementById("promql-output").textContent = JSON.stringify(data, null, 2);
}

async function loadRealPromTargets() {
  const res = await fetch("/api/prometheus/targets");
  const data = await res.json();
  document.getElementById("promql-output").textContent = JSON.stringify(data, null, 2);
}

// ---------------- Ansible Automation ----------------
async function loadAnsible() {
  const res = await fetch("/api/ansible/overview");
  const data = await res.json();

  const sel = document.getElementById("ans-playbook");
  if (sel) {
    const prev = sel.value;
    sel.innerHTML = (data.playbooks || [])
      .map((p) => `<option value="${p.filename}">${p.filename} — ${p.name}</option>`)
      .join("");
    if (prev && (data.playbooks || []).some((p) => p.filename === prev)) {
      sel.value = prev;
    }
    if (sel.value) await loadAnsiblePlaybook(sel.value);
  }

  document.getElementById("ans-inv-view").textContent = JSON.stringify(
    { roles: data.roles, inventory: data.inventory },
    null,
    2
  );
  await runAnsiblePing();
}

async function loadAnsiblePlaybook(filename) {
  const res = await fetch(`/api/ansible/playbook?name=${encodeURIComponent(filename)}`);
  const data = await res.json();
  document.getElementById("ans-yaml-view").textContent = data.content || data.error || "";
}

async function runAnsiblePing() {
  const res = await fetch("/api/ansible/ping");
  const data = await res.json();
  const el = document.getElementById("ans-ping-list");
  if (!el) return;
  if (data.connected === false || !res.ok) {
    el.innerHTML = `<div class="list-row">
      <div><strong>Ansible Not Connected</strong><div class="mono" style="font-size:0.72rem;color:var(--text-muted);">${data.error || "Configure Docker/WSL/SSH key on Forkline Home -> Tool Connections."}</div></div>
      <a class="btn btn--blue btn--sm" href="http://localhost:8000/?view=connections" target="_blank" rel="noopener">Connect on Forkline</a>
    </div>`;
    return;
  }
  el.innerHTML = `<pre class="code-block" style="width:100%;">${data.output || "Ping succeeded"}</pre>`;
}

async function executeAnsiblePlaybook() {
  const playbook = document.getElementById("ans-playbook")?.value || "cloud_deploy.yml";
  const deploy_env = document.getElementById("ans-env")?.value || "blue";
  const app_version = document.getElementById("ans-version")?.value.trim() || "";
  const sync_traffic = Boolean(document.getElementById("ans-sync")?.checked);

  document.getElementById("ans-console").textContent = `Executing playbook ${playbook} -> ${deploy_env.toUpperCase()}...`;
  const res = await fetch("/api/ansible/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ playbook, deploy_env, app_version, sync_traffic }),
  });
  const data = await res.json();
  document.getElementById("ans-console").textContent = data.log || data.error || JSON.stringify(data, null, 2);
  showToast(
    data.success
      ? `Ansible '${playbook}' succeeded -> ${deploy_env.toUpperCase()}`
      : `Ansible '${playbook}' completed with warning`,
    !res.ok
  );
  await runAnsiblePing();
  await fetchOverview();
}

function renderAuditRows(containerId, events) {
  const el = document.getElementById(containerId);
  if (!el) return;
  el.innerHTML = (events || [])
    .map((ev) => {
      const bad = ev.status === "FAILED" || ev.status === "ROLLBACK" || ev.status === "WARNING";
      const ts = (ev.created_at || "").replace("T", " ").slice(0, 19);
      return `<div class="list-row">
        <div>
          <strong>${ev.event_type} &bull; ${ev.target.toUpperCase()}</strong>
          <div style="color:var(--text-muted);font-size:0.75rem;">${ev.message}</div>
        </div>
        <div style="text-align:right;flex-shrink:0;">
          <span class="badge ${bad ? "badge--bad" : "badge--ok"}">${ev.status}</span>
          <div class="mono" style="font-size:0.69rem;color:var(--text-dim);margin-top:3px;">${ts} | B:${ev.blue_weight}%</div>
        </div>
      </div>`;
    })
    .join("");
}

function renderSmokeResults(smoke) {
  const el = document.getElementById("smoke-results");
  if (!el || !smoke) return;
  el.innerHTML = smoke.checks
    .map((c) => `<div class="list-row">
      <span><strong>${c.name}</strong> <span class="mono" style="color:var(--text-muted);margin-left:6px;">${c.path} (${c.http_code})</span></span>
      <span class="badge ${c.passed ? "badge--ok" : "badge--bad"}">${c.passed ? `PASS ${c.latency_ms}ms` : "FAIL"}</span>
    </div>`)
    .join("");
}

function renderLoadSummary(load) {
  if (!load) return;
  document.getElementById("load-blue").textContent = load.blue_hits ?? 0;
  document.getElementById("load-green").textContent = load.green_hits ?? 0;
  document.getElementById("load-ok").textContent = `${load.success_2xx ?? 0}/${load.requests ?? 0}`;
  document.getElementById("load-p95").textContent = `${load.p95_latency_ms ?? 0}ms`;
}

function drawLatencyChart(series) {
  const canvas = document.getElementById("latency-chart");
  if (!canvas || !series || series.length < 2) return;
  const rect = canvas.getBoundingClientRect();
  if (rect.width <= 0) return;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.floor(rect.width * dpr);
  canvas.height = Math.floor(rect.height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);

  const w = rect.width;
  const h = rect.height;
  ctx.clearRect(0, 0, w, h);

  const maxVal = Math.max(12, ...series.map((s) => Math.max(Number(s.blue_ms || 0), Number(s.green_ms || 0))));
  ctx.strokeStyle = "rgba(255,255,255,0.08)";
  ctx.lineWidth = 1;
  for (let i = 1; i <= 3; i++) {
    const y = (h / 4) * i;
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(w, y);
    ctx.stroke();
  }

  const plot = (key, color) => {
    const stepX = w / Math.max(1, series.length - 1);
    ctx.beginPath();
    series.forEach((pt, idx) => {
      const x = idx * stepX;
      const y = h - 14 - (Math.min(Number(pt[key] || 0), maxVal) / maxVal) * (h - 26);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.stroke();
  };

  plot("blue_ms", "#38bdf8");
  plot("green_ms", "#34d399");
}

function renderClusterDetails(prefix, node) {
  const setText = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.textContent = val;
  };
  setText(`${prefix}-ver`, node.version || "—");
  setText(`${prefix}-commit`, node.git_commit || "—");
  setText(`${prefix}-lat`, `${node.probe_latency_ms ?? 0}ms`);
  setText(`${prefix}-reqs`, node.requests_total ?? 0);
  setText(`${prefix}-uptime`, `${Math.round(node.uptime_seconds || 0)}s`);
  setText(`${prefix}-err`, `${node.error_rate_pct ?? 0}%`);
  setText(`${prefix}-delay`, `${node.injected_latency_ms ?? 0}ms`);
  setText(`${prefix}-prom`, node.prometheus_requests_total ?? 0);
  setText(`${prefix}-err-badge`, `${node.error_rate_pct ?? 0}% Err`);

  const chip = document.getElementById(`${prefix}-status-chip`);
  if (chip) {
    chip.className = `badge ${node.healthy ? "badge--ok" : "badge--bad"}`;
    chip.textContent = node.healthy ? "HEALTHY" : (node.reachable ? "UNHEALTHY" : "OFFLINE");
  }

  const navDot = document.getElementById(`nav-${prefix}-dot`);
  if (navDot) {
    navDot.className = node.healthy ? (prefix === "blue" ? "dot--blue" : "dot--green") : "dot--bad";
  }

  const tracesEl = document.getElementById(`${prefix}-traces`);
  if (tracesEl) {
    tracesEl.innerHTML = (node.recent_requests || [])
      .map((t) => `<div class="list-row mono">
        <span>${t.time} ${t.method} ${t.path}</span>
        <span class="badge ${t.status >= 500 ? "badge--bad" : "badge--ok"}">${t.status} (${t.duration_ms}ms)</span>
      </div>`)
      .join("") || '<div class="list-row">No traces recorded yet.</div>';
  }
}

async function fetchOverview() {
  try {
    const res = await fetch("/api/overview");
    const data = await res.json();

    const modePill = document.getElementById("mode-pill");
    const modeLabel = document.getElementById("mode-label");
    modePill.className = `mode-pill mode-pill--${data.mode}`;
    modeLabel.textContent =
      data.mode === "canary"
        ? `CANARY ${data.blue_weight}%B / ${data.green_weight}%G`
        : `100% ${data.mode.toUpperCase()}`;

    document.getElementById("cb-toggle").checked = Boolean(data.auto_rollback);
    document.getElementById("pipe-blue-pct").textContent = `${data.blue_weight}%`;
    document.getElementById("pipe-green-pct").textContent = `${data.green_weight}%`;
    document.getElementById("pipe-blue-bar").style.width = `${data.blue_weight}%`;
    document.getElementById("pipe-green-bar").style.width = `${data.green_weight}%`;

    const slider = document.getElementById("split-slider");
    if (slider && document.activeElement !== slider) {
      slider.value = data.blue_weight;
      updateSliderPreview(data.blue_weight);
    }

    renderClusterDetails("blue", data.blue);
    renderClusterDetails("green", data.green);
    if (data.last_smoke) renderSmokeResults(data.last_smoke);
    if (data.last_load) renderLoadSummary(data.last_load);
    renderAuditRows("overview-audit-list", (data.history || []).slice(0, 6));
    if (currentView === "traffic") drawLatencyChart(data.series);

    const footerHealth = document.getElementById("footer-health");
    if (footerHealth) {
      footerHealth.textContent = `Backend Active • Blue: ${data.blue.status.toUpperCase()} • Green: ${data.green.status.toUpperCase()}`;
    }
  } catch (err) {
    const footerHealth = document.getElementById("footer-health");
    if (footerHealth) footerHealth.textContent = "Backend unreachable";
  }
}

fetchOverview();
setInterval(fetchOverview, 2500);
