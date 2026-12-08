/* Cloud Release Platform — Node Dashboard Script */

document.addEventListener("pointermove", (e) => {
  document.querySelectorAll(".glass-surface").forEach((el) => {
    const rect = el.getBoundingClientRect();
    if (
      e.clientX >= rect.left - 40 &&
      e.clientX <= rect.right + 40 &&
      e.clientY >= rect.top - 40 &&
      e.clientY <= rect.bottom + 40
    ) {
      const x = ((e.clientX - rect.left) / rect.width) * 100;
      const y = ((e.clientY - rect.top) / rect.height) * 100;
      el.style.setProperty("--mx", `${x.toFixed(1)}%`);
      el.style.setProperty("--my", `${y.toFixed(1)}%`);
    }
  });
});

function renderTraceRows(items) {
  const container = document.getElementById("trace-list");
  if (!container) return;
  if (!items || !items.length) {
    container.innerHTML = '<div class="trace-row"><span>--:--:--</span><span>GET</span><span>/health</span><span class="trace-ok">200</span><span>1ms</span></div>';
    return;
  }
  container.innerHTML = items
    .map((item) => {
      const statusCls = item.status >= 500 ? "trace-err" : "trace-ok";
      return `<div class="trace-row">
        <span>${item.time}</span>
        <span>${item.method}</span>
        <span>${item.path}</span>
        <span class="${statusCls}">${item.status}</span>
        <span>${item.duration_ms}ms</span>
      </div>`;
    })
    .join("");
}

function refreshStatus() {
  fetch("/api/status")
    .then((r) => r.json())
    .then((data) => {
      document.getElementById("version").textContent = data.version;
      document.getElementById("env").textContent = data.environment.toUpperCase();
      document.getElementById("uptime").textContent = Math.round(data.uptime_seconds) + "s";
      document.getElementById("git-commit").textContent = data.git_commit || "unknown";
      document.getElementById("build-date").textContent = data.deployment_timestamp;
      document.getElementById("deploy-ts").textContent = data.deployment_timestamp;

      const reqEl = document.getElementById("req-total");
      if (reqEl) reqEl.textContent = data.requests_total ?? 0;

      const latEl = document.getElementById("avg-lat");
      if (latEl) latEl.textContent = `${data.avg_latency_ms ?? 0}ms / ${data.p95_latency_ms ?? 0}ms`;

      const healthEl = document.getElementById("health-status");
      if (data.status === "healthy") {
        healthEl.innerHTML = '<span class="status-healthy">HEALTHY</span>';
      } else {
        healthEl.innerHTML = '<span class="status-unhealthy">UNHEALTHY</span>';
      }

      document.body.setAttribute("data-env", data.environment.toLowerCase());
      renderTraceRows(data.recent_requests);
    })
    .catch((err) => console.error("Status fetch error:", err));
}

function simulateFailure() {
  fetch("/simulate-failure", { method: "POST" })
    .then((r) => r.json())
    .then((data) => {
      document.getElementById("sim-feedback").textContent = data.message;
      refreshStatus();
    });
}

function simulateRecovery() {
  fetch("/simulate-recovery", { method: "POST" })
    .then((r) => r.json())
    .then((data) => {
      document.getElementById("sim-feedback").textContent = data.message;
      refreshStatus();
    });
}

function injectLatency(ms) {
  fetch("/api/latency", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ latency_ms: ms }),
  })
    .then((r) => r.json())
    .then((data) => {
      document.getElementById("sim-feedback").textContent = data.message;
      refreshStatus();
    });
}

function resetNodeTelemetry() {
  fetch("/api/reset", { method: "POST" })
    .then((r) => r.json())
    .then((data) => {
      document.getElementById("sim-feedback").textContent = data.message;
      refreshStatus();
    });
}

refreshStatus();
setInterval(refreshStatus, 2500);
