#!/usr/bin/env bash
# =============================================================================
# Cloud Blue-Green Traffic Switcher
# =============================================================================
set -e

TARGET_ENV="${1}"
CONF_DIR="./nginx/conf.d"
ACTIVE_CONF="${CONF_DIR}/upstream-active.conf"

if [[ -z "$TARGET_ENV" ]]; then
    echo "Usage: $0 [blue|green]"
    exit 1
fi

echo "================================================="
echo " Initiating Traffic Switch to: ${TARGET_ENV^^}"
echo "================================================="

# Pre-promotion health verification
if [[ "$TARGET_ENV" == "blue" ]]; then
    PORT=8001
else
    PORT=8002
fi

echo ">> Checking health of target candidate on port ${PORT}..."
HEALTH_STATUS=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:${PORT}/health" || echo "000")

if [[ "$HEALTH_STATUS" != "200" ]]; then
    echo "ERROR: Target candidate ${TARGET_ENV} failed health check (HTTP ${HEALTH_STATUS}). Aborting promotion!"
    exit 1
fi

echo ">> Health check PASSED (HTTP 200). Writing active upstream routing..."
cat <<EOF > "${ACTIVE_CONF}"
# Active upstream dynamically promoted to ${TARGET_ENV}
upstream active_app {
    server ${TARGET_ENV}:8000;
}
EOF

# Reload Nginx if running in container
if docker ps | grep -q "nginx"; then
    echo ">> Gracefully reloading Nginx worker processes..."
    docker exec nginx-proxy nginx -s reload
else
    echo ">> Reloading local gateway state..."
    curl -s -X POST -H "Content-Type: application/json" -d "{\"target\": \"${TARGET_ENV}\"}" http://127.0.0.1:8000/api/gateway/switch > /dev/null || true
fi

echo ">> Traffic successfully switched to ${TARGET_ENV^^}!"
