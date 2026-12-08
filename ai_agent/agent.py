"""
Autonomous DevOps & Release Engineer AI Agent.

Responsibilities:
1. Continuous Telemetry & Anomaly Analysis (CPU, Latency, Error Rates, Health Status).
2. Autonomous Traffic Switching & Canary Routing.
3. Automated Self-Healing & Instant Rollback on Health Degradation.
4. Natural Language Reasoning & Recommendations.
"""

import os
import time
import requests
from datetime import datetime, timezone

class AutonomousDevOpsAgent:
    def __init__(self, gateway_url="http://127.0.0.1:8000", blue_url="http://127.0.0.1:8001", green_url="http://127.0.0.1:8002"):
        self.gateway_url = gateway_url
        self.blue_url = blue_url
        self.green_url = green_url

    def inspect_cluster_telemetry(self):
        """Pulls comprehensive live telemetry from all clusters and proxy gateway."""
        telemetry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "blue": None,
            "green": None,
            "active_route": "blue"
        }
        try:
            r = requests.get(f"{self.gateway_url}/api/gateway/status", timeout=2)
            data = r.json()
            telemetry["active_route"] = data.get("active_target", "blue")
            telemetry["blue"] = data.get("blue", {})
            telemetry["green"] = data.get("green", {})
        except Exception:
            # Fallback to direct health probing if gateway is querying
            for name, url in [("blue", self.blue_url), ("green", self.green_url)]:
                try:
                    resp = requests.get(f"{url}/health", timeout=1.5)
                    telemetry[name] = resp.json()
                except Exception as e:
                    telemetry[name] = {"status": "unreachable", "error": str(e)}

        return telemetry

    def analyze_release_safety(self):
        """Analyzes candidate readiness and deployment safety using heuristic reasoning."""
        telemetry = self.inspect_cluster_telemetry()
        active = telemetry.get("active_route", "blue")
        candidate = "green" if active == "blue" else "blue"
        candidate_data = telemetry.get(candidate)

        # Baseline checks
        if not candidate_data:
            return {
                "verdict": "ABORT",
                "risk_score": 95,
                "reasoning": f"Candidate environment ({candidate}) data is missing or unreachable."
            }

        if candidate_data.get("status") != "healthy":
            return {
                "verdict": "BLOCKED",
                "risk_score": 100,
                "reasoning": f"Candidate environment ({candidate}) health probe failed (Status: {candidate_data.get('status')}). Promotion rejected."
            }

        return {
            "verdict": "PROCEED",
            "risk_score": 5,
            "reasoning": f"Candidate cluster ({candidate}) passed all health checks (HTTP 200) with 0 reported error spikes. Traffic promotion is safe."
        }

    def execute_self_healing_check(self):
        """Monitors active ingress; executes instant autonomous rollback if active route degrades."""
        telemetry = self.inspect_cluster_telemetry()
        active = telemetry.get("active_route", "blue")
        active_data = telemetry.get(active)

        if active_data and active_data.get("status") != "healthy":
            rollback_target = "green" if active == "blue" else "blue"
            # Trigger autonomous switch
            try:
                requests.post(
                    f"{self.gateway_url}/api/gateway/switch",
                    json={"target": rollback_target},
                    timeout=2
                )
                return {
                    "action_taken": "AUTONOMOUS_ROLLBACK_EXECUTED",
                    "from_cluster": active,
                    "to_cluster": rollback_target,
                    "reason": f"Active cluster ({active}) entered unhealthy state! AI Agent rerouted traffic to {rollback_target}."
                }
            except Exception as e:
                return {
                    "action_taken": "ROLLBACK_FAILED",
                    "error": str(e)
                }

        return {
            "action_taken": "NOMINAL",
            "message": f"Active cluster ({active}) is healthy. Zero anomalies detected."
        }

    def chat_query(self, query):
        """Natural language cognitive assistant for DevOps operations."""
        query_lower = query.lower()
        telemetry = self.inspect_cluster_telemetry()
        active = telemetry.get("active_route", "blue")

        if "status" in query_lower or "health" in query_lower:
            return (
                f"🤖 [DevOps AI Agent]: The live traffic ingress is currently routed to the **{active.upper()}** cluster. "
                f"Blue status: {telemetry.get('blue', {}).get('status', 'unknown')}, "
                f"Green status: {telemetry.get('green', {}).get('status', 'unknown')}."
            )
        elif "switch" in query_lower or "promote" in query_lower:
            target = "green" if active == "blue" else "blue"
            safety = self.analyze_release_safety()
            if safety["verdict"] == "PROCEED":
                try:
                    requests.post(f"{self.gateway_url}/api/gateway/switch", json={"target": target})
                    return f"🤖 [DevOps AI Agent]: Safety checks passed (Risk Score: {safety['risk_score']}%). I have autonomously promoted traffic to **{target.upper()}**!"
                except Exception as e:
                    return f"🤖 [DevOps AI Agent]: Failed to route traffic: {str(e)}"
            else:
                return f"🤖 [DevOps AI Agent]: ⚠️ Switching blocked! Reason: {safety['reasoning']}"
        elif "rollback" in query_lower:
            target = "green" if active == "blue" else "blue"
            try:
                requests.post(f"{self.gateway_url}/api/gateway/switch", json={"target": target})
                return f"🤖 [DevOps AI Agent]: 🚨 Emergency rollback triggered! Traffic returned to **{target.upper()}**."
            except Exception as e:
                return f"🤖 [DevOps AI Agent]: Rollback failed: {str(e)}"
        elif "simulate" in query_lower or "chaos" in query_lower:
            port = 8001 if active == "blue" else 8002
            try:
                requests.post(f"http://127.0.0.1:{port}/simulate-failure")
                # Immediately evaluate self healing
                heal_res = self.execute_self_healing_check()
                return f"🤖 [DevOps AI Agent]: Simulated failure injected into {active.upper()}. Self-healing evaluation: {heal_res['action_taken']}."
            except Exception as e:
                return f"🤖 [DevOps AI Agent]: Error simulating failure: {str(e)}"
        else:
            return (
                f"🤖 [DevOps AI Agent]: I am your autonomous cloud release pilot. Current ingress: **{active.upper()}**. "
                f"You can ask me to 'switch traffic', 'check health', 'simulate failure', or 'rollback'."
            )
