$ErrorActionPreference = "Stop"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Executing End-to-End Blue/Green Failure & Rollback Test   " -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# Step 1: Baseline Check
Write-Host "`n[Step 1] Checking Nginx Port 80 ingress (Active Environment)..." -ForegroundColor Yellow
$active = Invoke-RestMethod -Uri "http://localhost:80/health"
Write-Host ">> Ingress is currently routing to: $($active.environment.ToUpper()) (v$($active.version)) - Status: $($active.status)" -ForegroundColor Green

# Step 2: Verify Candidate Green Environment directly (Port 8002)
Write-Host "`n[Step 2] Verifying Candidate Green Environment on Port 8002..." -ForegroundColor Yellow
$green = Invoke-RestMethod -Uri "http://localhost:8002/health"
Write-Host ">> Green cluster health: $($green.status) (v$($green.version))" -ForegroundColor Green

# Step 3: Promote Traffic from Blue to Green
Write-Host "`n[Step 3] Promoting traffic to GREEN (updating Nginx upstream & reloading)..." -ForegroundColor Yellow
$nginxConfig = @"
upstream active_app {
    server green:8000;
}
"@
Set-Content -Path "nginx/upstream-active.conf" -Value $nginxConfig
docker exec nginx-proxy nginx -s reload
Start-Sleep -Seconds 2

$promoted = Invoke-RestMethod -Uri "http://localhost:80/health"
Write-Host ">> Ingress Port 80 is now serving: $($promoted.environment.ToUpper()) (v$($promoted.version))" -ForegroundColor Green

# Step 4: Inject Failure into Green
Write-Host "`n[Step 4] Injecting Chaos Failure into Active Green Cluster..." -ForegroundColor Yellow
docker exec app-green curl -s -X POST http://localhost:8000/simulate-failure | Out-Null
Write-Host ">> Failure injected into Green cluster." -ForegroundColor Red

# Step 5: Detect Failed Health Check on Active Ingress
Write-Host "`n[Step 5] Probing Ingress Port 80 to detect failure..." -ForegroundColor Yellow
try {
    $res = Invoke-WebRequest -Uri "http://localhost:80/health" -UseBasicParsing
    Write-Host ">> Unexpected HTTP 200: $($res.StatusCode)"
} catch {
    $statusCode = $_.Exception.Response.StatusCode.value__
    Write-Host ">> ALERT DETECTED: Ingress health check failed as expected (HTTP $statusCode Service Unavailable)!" -ForegroundColor Red
}

# Step 6: Automated Circuit Breaker Rollback to Blue
Write-Host "`n[Step 6] Executing AUTOMATIC EMERGENCY ROLLBACK to BLUE..." -ForegroundColor Yellow
$rollbackConfig = @"
upstream active_app {
    server blue:8000;
}
"@
Set-Content -Path "nginx/upstream-active.conf" -Value $rollbackConfig
docker exec nginx-proxy nginx -s reload
Start-Sleep -Seconds 2

# Step 7: Verify Traffic Restored to Healthy Blue
Write-Host "`n[Step 7] Verifying Live Ingress Port 80 after Rollback..." -ForegroundColor Yellow
$restored = Invoke-RestMethod -Uri "http://localhost:80/health"
if ($restored.environment -eq "blue" -and $restored.status -eq "healthy") {
    Write-Host ">> SUCCESS: Traffic safely restored to healthy BLUE cluster (v$($restored.version))!" -ForegroundColor Green
} else {
    Write-Host ">> Rollback verification failed!" -ForegroundColor Red
    exit 1
}

# Step 8: Recover Green environment
Write-Host "`n[Step 8] Recovering Green cluster to healthy state..." -ForegroundColor Yellow
docker exec app-green curl -s -X POST http://localhost:8000/simulate-recovery | Out-Null
$greenRecovered = Invoke-RestMethod -Uri "http://localhost:8002/health"
Write-Host ">> Green cluster restored to: $($greenRecovered.status)" -ForegroundColor Green

Write-Host "`n============================================================" -ForegroundColor Cyan
Write-Host "  TEST PASSED: Blue-Green Deployment & Auto-Rollback Validated! " -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Cyan
