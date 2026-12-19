param(
    [ValidateSet("start", "stop", "restart", "status", "logs")]
    [string]$Action = "start",

    [switch]$NoOpen
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Test-DockerEngine {
    docker info *> $null
    return $LASTEXITCODE -eq 0
}

function Start-DockerDesktop {
    if (Test-DockerEngine) {
        return
    }

    $desktopPaths = @(
        "$Env:ProgramFiles\Docker\Docker\Docker Desktop.exe",
        "${Env:ProgramFiles(x86)}\Docker\Docker\Docker Desktop.exe"
    )

    $desktop = $desktopPaths | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if (-not $desktop) {
        throw "Docker Desktop was not found. Install Docker Desktop, then rerun this script."
    }

    Write-Host "Starting Docker Desktop..."
    Start-Process $desktop

    $deadline = (Get-Date).AddMinutes(3)
    do {
        Start-Sleep -Seconds 3
    } while (-not (Test-DockerEngine) -and (Get-Date) -lt $deadline)

    if (-not (Test-DockerEngine)) {
        throw "Docker Engine did not become ready within 3 minutes."
    }
}

function Get-EnvValue {
    param([string]$Name, [string]$Fallback)

    if (-not (Test-Path ".env")) {
        return $Fallback
    }

    $line = Get-Content ".env" | Where-Object { $_ -match "^$([regex]::Escape($Name))=" } | Select-Object -First 1
    if (-not $line) {
        return $Fallback
    }

    return ($line -split "=", 2)[1].Trim()
}

switch ($Action) {
    "start" {
        Start-DockerDesktop

        if (-not (Test-Path ".env")) {
            Copy-Item ".env.example" ".env"
            Write-Host "Created .env from .env.example."
        }

        Write-Host "Starting and building the Ethos stack..."
        docker compose up -d --build --wait
        if ($LASTEXITCODE -ne 0) {
            throw "Docker Compose failed to start Ethos."
        }

        $httpPort = Get-EnvValue "HTTP_PORT" "8080"
        $url = "http://localhost:$httpPort"
        Write-Host ""
        Write-Host "Ethos is running at $url"
        Write-Host "Health: $url/api/v1/health"

        if (-not $NoOpen) {
            Start-Process $url
        }
    }
    "stop" {
        Start-DockerDesktop
        docker compose down
    }
    "restart" {
        Start-DockerDesktop
        docker compose down
        docker compose up -d --build --wait
        if ($LASTEXITCODE -ne 0) {
            throw "Docker Compose failed to restart Ethos."
        }
    }
    "status" {
        Start-DockerDesktop
        docker compose ps
    }
    "logs" {
        Start-DockerDesktop
        docker compose logs -f
    }
}
