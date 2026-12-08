#!/usr/bin/env bash
# =============================================================================
# Cloud Health Checker with Retry Logic
# =============================================================================
URL="${1:-http://127.0.0.1:8000/health}"
MAX_RETRIES=10
DELAY=2

echo "Validating health on endpoint: ${URL}"

for i in $(seq 1 $MAX_RETRIES); do
    STATUS=$(curl -s -o /dev/null -w "%{http_code}" "${URL}" || echo "000")
    if [[ "$STATUS" == "200" ]]; then
        echo ">> Health check PASSED (HTTP 200) on attempt $i."
        exit 0
    else
        echo ">> Attempt $i: Received HTTP ${STATUS}, retrying in ${DELAY}s..."
        sleep $DELAY
    fi
done

echo "FATAL: Health check failed after $MAX_RETRIES attempts."
exit 1
