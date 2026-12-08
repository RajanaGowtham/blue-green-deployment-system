#!/usr/bin/env bash
# =============================================================================
# Cloud Smoke Test Suite
# =============================================================================
TARGET="${1:-blue}"
PORT="8001"
if [[ "$TARGET" == "green" ]]; then
    PORT="8002"
fi

BASE_URL="http://127.0.0.1:${PORT}"
echo "================================================="
echo " Running Smoke Tests on Candidate: ${TARGET^^} (${BASE_URL})"
echo "================================================="

# Test 1: Homepage
echo -n "Test 1: GET / (Homepage) ... "
CODE=$(curl -s -o /dev/null -w "%{http_code}" "${BASE_URL}/")
if [[ "$CODE" == "200" ]]; then echo "PASSED"; else echo "FAILED (HTTP $CODE)"; exit 1; fi

# Test 2: Health
echo -n "Test 2: GET /health ... "
CODE=$(curl -s -o /dev/null -w "%{http_code}" "${BASE_URL}/health")
if [[ "$CODE" == "200" ]]; then echo "PASSED"; else echo "FAILED (HTTP $CODE)"; exit 1; fi

# Test 3: Version
echo -n "Test 3: GET /version ... "
CODE=$(curl -s -o /dev/null -w "%{http_code}" "${BASE_URL}/version")
if [[ "$CODE" == "200" ]]; then echo "PASSED"; else echo "FAILED (HTTP $CODE)"; exit 1; fi

# Test 4: Metrics (Prometheus)
echo -n "Test 4: GET /metrics ... "
CODE=$(curl -s -o /dev/null -w "%{http_code}" "${BASE_URL}/metrics")
if [[ "$CODE" == "200" ]]; then echo "PASSED"; else echo "FAILED (HTTP $CODE)"; exit 1; fi

echo "================================================="
echo " ALL SMOKE TESTS PASSED FOR ${TARGET^^}!"
echo "================================================="
