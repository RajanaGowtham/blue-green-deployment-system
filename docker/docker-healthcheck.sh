#!/bin/sh
# =============================================================================
# Docker Health Check Script
# =============================================================================
# Used by the HEALTHCHECK instruction in the Dockerfile.
# Checks the /health endpoint and exits with:
#   0 — healthy
#   1 — unhealthy
# =============================================================================

set -e

HEALTH_URL="${HEALTH_CHECK_URL:-http://localhost:${PORT:-8000}/health}"

# Attempt the health check with a 5-second timeout
response=$(curl --silent --fail --max-time 5 "${HEALTH_URL}") || exit 1

# Optionally verify the response contains a healthy status
echo "${response}" | grep -q '"status"' || exit 1

exit 0
