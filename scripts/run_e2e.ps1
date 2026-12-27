param(
    [switch]$KeepStack,
    [switch]$Rebuild
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$ComposeProject = "teamloom-e2e"
$ComposeFile = Join-Path $RepoRoot "docker-compose.e2e.yml"
$E2EDir = Join-Path $RepoRoot "e2e"

function Wait-HttpReady {
    param(
        [string]$Url,
        [int]$TimeoutSeconds = 90
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
            if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400) {
                return
            }
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }
    throw "Timed out waiting for $Url"
}

Push-Location $RepoRoot
$exitCode = 1
try {
    if (-not (Test-Path (Join-Path $E2EDir "node_modules"))) {
        Write-Host "[E2E] Installing Playwright dependencies..."
        npm --prefix $E2EDir install
        if ($LASTEXITCODE -ne 0) { throw "npm install failed" }
    }

    Write-Host "[E2E] Ensuring Playwright Chromium browser is installed..."
    npx --prefix $E2EDir playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw "playwright install chromium failed" }

    Write-Host "[E2E] Cleaning any previous E2E stack..."
    docker compose -p $ComposeProject -f $ComposeFile down -v --remove-orphans | Out-Null

    Write-Host "[E2E] Starting isolated E2E stack..."
    $appImage = docker images -q "teamloom-e2e-e2e_app:latest"
    $feImage = docker images -q "teamloom-e2e-e2e_frontend:latest"
    if ($Rebuild -or -not $appImage -or -not $feImage) {
        docker compose -p $ComposeProject -f $ComposeFile up -d --build
    } else {
        docker compose -p $ComposeProject -f $ComposeFile up -d
    }
    if ($LASTEXITCODE -ne 0) { throw "docker compose up failed" }

    Write-Host "[E2E] Waiting for API, Frontend, and Mailpit..."
    Wait-HttpReady -Url "http://localhost:18000/"
    Wait-HttpReady -Url "http://localhost:15173/"
    Wait-HttpReady -Url "http://localhost:18025/api/v1/messages"

    Write-Host "[E2E] Running Playwright suite..."
    npm --prefix $E2EDir test
    $exitCode = $LASTEXITCODE
}
finally {
    if (-not $KeepStack) {
        Write-Host "[E2E] Tearing down isolated E2E stack and volumes..."
        docker compose -p $ComposeProject -f $ComposeFile down -v --remove-orphans | Out-Null
    }
    Pop-Location
}

exit $exitCode
