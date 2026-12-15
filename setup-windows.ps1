# Muse Roblox MCP bridge setup (Windows, read-only)
# Examples:
#   .\setup-windows.ps1                    # Cloudflare Quick Tunnel (default)
#   .\setup-windows.ps1 -Tunnel ngrok      # ngrok (stable dev domain)
#   .\setup-windows.ps1 -Tunnel local      # this computer only
param(
  [ValidateSet("cloudflare", "ngrok", "local")]
  [string]$Tunnel = "cloudflare",
  [int]$Port = 8765
)
$ErrorActionPreference = "Stop"

Write-Host "== Checking prerequisites ==" -ForegroundColor Cyan
$bat = Join-Path $env:LOCALAPPDATA "Roblox\mcp.bat"
if (-not (Test-Path $bat)) {
  Write-Host "Roblox Studio MCP not found at $bat" -ForegroundColor Red
  Write-Host "Update Studio, open a place, then: Assistant -> ... -> Settings -> MCP Servers -> enable 'Enable Studio as MCP server'. Re-run this."
  exit 1
}
Write-Host "Studio MCP found: $bat"

$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { Write-Host "Install Python 3.10+ from python.org (tick Add to PATH), then re-run." -ForegroundColor Red; exit 1 }
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 'Python 3.10+ is required')"
if ($LASTEXITCODE -ne 0) { exit 1 }

$tunnelCommand = $null
if ($Tunnel -eq "cloudflare") {
  $tunnelCommand = Get-Command cloudflared -ErrorAction SilentlyContinue
  if (-not $tunnelCommand) {
    Write-Host "cloudflared is not installed." -ForegroundColor Red
    Write-Host "Install it with: winget install --id Cloudflare.cloudflared"
    Write-Host "Then open a new PowerShell window and re-run this setup."
    exit 1
  }
} elseif ($Tunnel -eq "ngrok") {
  $tunnelCommand = Get-Command ngrok -ErrorAction SilentlyContinue
  if (-not $tunnelCommand) {
    Write-Host "ngrok is not installed." -ForegroundColor Red
    Write-Host "Install it with: winget install ngrok -s msstore"
    Write-Host "Then add your free account token: ngrok config add-authtoken <YOUR_TOKEN>"
    exit 1
  }
}

Write-Host "`n== API key ==" -ForegroundColor Cyan
$dir = Join-Path $env:USERPROFILE ".muse-roblox-mcp"
New-Item -ItemType Directory -Force $dir | Out-Null
$keyFile = Join-Path $dir "api-key.txt"
if (Test-Path $keyFile) {
  $key = (Get-Content $keyFile -Raw).Trim()
  if ($key.Length -lt 32) { Write-Host "Existing key is too short. Delete $keyFile and re-run to generate a safe key." -ForegroundColor Red; exit 1 }
  Write-Host "Reusing existing key in $keyFile"
} else {
  $bytes = New-Object byte[] 32
  [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  $key = [Convert]::ToBase64String($bytes).TrimEnd("=").Replace("+", "-").Replace("/", "_")
  Set-Content -Path $keyFile -Value $key -NoNewline
  icacls $keyFile /inheritance:r /grant:r "$($env:USERNAME):F" | Out-Null
  Write-Host "New key saved (only you can read it): $keyFile"
}
$key | Set-Clipboard
Write-Host "Key copied to clipboard. Paste it ONLY into Muse's secure sign-in page when Muse asks - never in chat." -ForegroundColor Yellow

$env:BRIDGE_API_KEY = $key
$env:BRIDGE_PORT = "$Port"

if ($Tunnel -eq "local") {
  Write-Host "`n== Local-only mode ==" -ForegroundColor Cyan
  Write-Host "Bridge: http://127.0.0.1:$Port/mcp"
  Write-Host "Only software on this computer can reach it. Remote Muse cannot connect in local mode."
  Write-Host "Keep Studio open. Ctrl+C stops the bridge."
  python (Join-Path $PSScriptRoot "bridge.py")
  exit $LASTEXITCODE
}

$logDir = Join-Path $dir "logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$bridgeOut = Join-Path $logDir "bridge.out.log"
$bridgeErr = Join-Path $logDir "bridge.err.log"
$tunnelOut = Join-Path $logDir "tunnel.out.log"
$tunnelErr = Join-Path $logDir "tunnel.err.log"
Remove-Item $bridgeOut, $bridgeErr, $tunnelOut, $tunnelErr -ErrorAction SilentlyContinue

$bridgeProcess = $null
$tunnelProcess = $null
try {
  Write-Host "`n== Starting read-only bridge on 127.0.0.1:$Port ==" -ForegroundColor Cyan
  $bridgeProcess = Start-Process python -ArgumentList @((Join-Path $PSScriptRoot "bridge.py")) `
    -WorkingDirectory $PSScriptRoot -NoNewWindow -PassThru `
    -RedirectStandardOutput $bridgeOut -RedirectStandardError $bridgeErr

  $healthy = $false
  for ($i = 0; $i -lt 50; $i++) {
    if ($bridgeProcess.HasExited) { break }
    try {
      $response = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Port/health" `
        -Headers @{ Authorization = "Bearer $key" } -TimeoutSec 2
      if ($response.StatusCode -eq 200) { $healthy = $true; break }
    } catch { Start-Sleep -Milliseconds 200 }
  }
  if (-not $healthy) {
    Write-Host "Bridge did not become healthy. Check $bridgeErr" -ForegroundColor Red
    if (Test-Path $bridgeErr) { Get-Content $bridgeErr -Tail 20 }
    exit 1
  }

  if ($Tunnel -eq "cloudflare") {
    Write-Host "`n== Starting Cloudflare Quick Tunnel ==" -ForegroundColor Cyan
    Write-Host "No Cloudflare account or domain needed. The hostname changes every restart."
    $args = @("tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:$Port")
    $pattern = "https://[a-z0-9-]+\.trycloudflare\.com"
  } else {
    Write-Host "`n== Starting ngrok tunnel ==" -ForegroundColor Cyan
    Write-Host "Your free ngrok dev domain should stay stable between restarts."
    $args = @("http", "$Port", "--log=stdout", "--log-format=json")
    $pattern = "https://[a-z0-9.-]+\.ngrok(?:-free)?\.(?:app|dev)"
  }

  $tunnelProcess = Start-Process $tunnelCommand.Source -ArgumentList $args `
    -WorkingDirectory $PSScriptRoot -NoNewWindow -PassThru `
    -RedirectStandardOutput $tunnelOut -RedirectStandardError $tunnelErr

  $url = $null
  for ($i = 0; $i -lt 150; $i++) {
    if ($tunnelProcess.HasExited) { break }
    foreach ($file in @($tunnelOut, $tunnelErr)) {
      if (Test-Path $file) {
        $match = Select-String -Path $file -Pattern $pattern | Select-Object -First 1
        if ($match) { $url = $match.Matches[0].Value; break }
      }
    }
    if ($url) { break }
    Start-Sleep -Milliseconds 200
  }
  if (-not $url) {
    Write-Host "Tunnel did not return a URL. Check $tunnelOut and $tunnelErr" -ForegroundColor Red
    if (Test-Path $tunnelErr) { Get-Content $tunnelErr -Tail 20 }
    if (Test-Path $tunnelOut) { Get-Content $tunnelOut -Tail 20 }
    exit 1
  }

  $hostName = ([Uri]$url).Host
  Set-Content -Path (Join-Path $dir "tunnel-host.txt") -Value $hostName -NoNewline
  Write-Host "`n============================================================" -ForegroundColor Green
  Write-Host "READY - tell Muse this hostname (not the API key):" -ForegroundColor Green
  Write-Host $hostName -ForegroundColor Green
  Write-Host "Full bridge URL: $url/mcp"
  Write-Host "The API key is on your clipboard for Muse's secure page."
  Write-Host "Keep Studio and this window open. Ctrl+C stops bridge + tunnel."
  Write-Host "============================================================" -ForegroundColor Green

  while (-not $bridgeProcess.HasExited -and -not $tunnelProcess.HasExited) {
    Start-Sleep -Seconds 1
  }
  Write-Host "Bridge or tunnel stopped. Check logs in $logDir" -ForegroundColor Yellow
} finally {
  foreach ($process in @($tunnelProcess, $bridgeProcess)) {
    if ($process -and -not $process.HasExited) {
      Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    }
  }
  Remove-Item Env:BRIDGE_API_KEY -ErrorAction SilentlyContinue
}
