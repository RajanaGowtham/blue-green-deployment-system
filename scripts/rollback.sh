#!/usr/bin/env bash
# =============================================================================
# Cloud Rollback Orchestrator
# =============================================================================
set -e

echo "================================================="
echo " ALERT: Executing Automated Emergency Rollback"
echo "================================================="

CURRENT_TARGET=$(curl -s http://127.0.0.1:8000/api/gateway/status | grep -o '"active_target":"[^"]*' | cut -d'"' -f4 || echo "unknown")

if [[ "$CURRENT_TARGET" == "blue" ]]; then
    ROLLBACK_TARGET="green"
else
    ROLLBACK_TARGET="blue"
fi

echo ">> Rolling back from ${CURRENT_TARGET} -> ${ROLLBACK_TARGET}..."
bash scripts/switch-traffic.sh "${ROLLBACK_TARGET}"

echo ">> Verifying stability of rollback target..."
bash scripts/health-check.sh "http://127.0.0.1:8000/api/gateway/status"

echo ">> Rollback completed successfully. Traffic restored to ${ROLLBACK_TARGET^^}."
