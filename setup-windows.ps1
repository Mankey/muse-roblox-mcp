# Muse Roblox MCP bridge setup (Windows, read-only by default)
# Examples:
#   .\setup-windows.ps1                    # Cloudflare Quick Tunnel (default, no account)
#   .\setup-windows.ps1 -Tunnel ngrok      # ngrok (stable dev domain, free account)
#   .\setup-windows.ps1 -Tunnel ngrok -NgrokDomain your-name.ngrok-free.dev
#   .\setup-windows.ps1 -Tunnel local      # this computer only
#   .\setup-windows.ps1 -AllowWrite        # ALSO allow execute_luau/multi_edit/play (see README security)
param(
  [ValidateSet("cloudflare", "ngrok", "local")]
  [string]$Tunnel = "cloudflare",
  [int]$Port = 8765,
  [string]$NgrokDomain = "",
  [switch]$AllowWrite
)
$ErrorActionPreference = "Stop"

# Windows PowerShell 5.1 Start-Process joins -ArgumentList with spaces
# WITHOUT quoting: a folder like "muse-roblox-mcp (1)" splits into two
# arguments and Python cannot open the file. Quote every argument.
function Quote-ProcessArgs($argsList) {
  return ($argsList | ForEach-Object {
    if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
  }) -join ' '
}
# PS 5.1 Set-Content -Encoding UTF8 writes a BOM that breaks JSON/text
# parsers downstream. Always write no-BOM.
function Write-NoBomText($path, $text) {
  [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding($false)))
}
function Stop-Tree($process) {
  if ($process -and -not $process.HasExited) {
    # /T kills the whole tree; killing only the wrapper orphans children.
    & taskkill /T /F /PID $process.Id 2>$null | Out-Null
  }
}

Write-Host "== Checking prerequisites ==" -ForegroundColor Cyan
$bat = Join-Path $env:LOCALAPPDATA "Roblox\mcp.bat"
if (-not (Test-Path $bat)) {
  Write-Host "Roblox Studio MCP not found at $bat" -ForegroundColor Red
  Write-Host "Update Studio, open a place, then: Assistant -> ... -> Settings -> MCP Servers -> enable 'Enable Studio as MCP server'. Re-run this."
  exit 1
}
Write-Host "Studio MCP found: $bat"
$bridgePy = Join-Path $PSScriptRoot "bridge.py"
if (-not (Test-Path $bridgePy)) {
  Write-Host "bridge.py not found next to this script ($bridgePy). Unzip/clone the whole repo, then re-run." -ForegroundColor Red
  exit 1
}
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { Write-Host "Install Python 3.10+ from python.org (tick Add to PATH), then re-run." -ForegroundColor Red; exit 1 }
$pythonExe = $py.Source
& $pythonExe -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 'Python 3.10+ is required')"
if ($LASTEXITCODE -ne 0) { exit 1 }

$tunnelCommand = $null
if ($Tunnel -eq "cloudflare") {
  $tunnelCommand = Get-Command cloudflared -ErrorAction SilentlyContinue
  if (-not $tunnelCommand) {
    Write-Host "cloudflared is not installed." -ForegroundColor Red
    Write-Host "Install it with: winget install --id Cloudflare.cloudflared"
    Write-Host "Tip: ngrok (-Tunnel ngrok) gives a stable hostname and avoids Cloudflare Quick Tunnel rate limits / egress blocks."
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
  $key = (Get-Content $keyFile -Raw).Trim().Trim([char]0xFEFF)
  if ($key.Length -lt 32) { Write-Host "Existing key is too short. Delete $keyFile and re-run to generate a safe key." -ForegroundColor Red; exit 1 }
  Write-Host "Reusing existing key in $keyFile"
} else {
  $bytes = New-Object byte[] 32
  [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  $key = [Convert]::ToBase64String($bytes).TrimEnd("=").Replace("+", "-").Replace("/", "_")
  Write-NoBomText $keyFile $key
  icacls $keyFile /inheritance:r /grant:r "$($env:USERNAME):F" | Out-Null
  Write-Host "New key saved (only you can read it): $keyFile"
}
# Reserved ngrok domain: pass -NgrokDomain once, it is saved and reused,
# so the hostname (and Muse's saved credential) never changes.
$ngrokDomainFile = Join-Path $dir "ngrok-domain.txt"
if ($NgrokDomain) {
  Write-NoBomText $ngrokDomainFile $NgrokDomain.Trim()
} elseif (Test-Path $ngrokDomainFile) {
  $NgrokDomain = (Get-Content $ngrokDomainFile -Raw).Trim().Trim([char]0xFEFF)
}

$env:BRIDGE_API_KEY = $key
$env:BRIDGE_PORT = "$Port"
if ($AllowWrite) {
  $env:BRIDGE_ALLOW_WRITE = "1"
  Write-Host "WRITE ENABLED: Muse will be able to execute Luau, edit scripts, and start/stop play. Keep your place saved/versioned." -ForegroundColor Yellow
} else {
  Remove-Item Env:BRIDGE_ALLOW_WRITE -ErrorAction SilentlyContinue
  Write-Host "Read-only mode (default). Add -AllowWrite only if you want Muse to edit/run code."
}

if ($Tunnel -eq "local") {
  Write-Host "`n== Local-only mode ==" -ForegroundColor Cyan
  Write-Host "Bridge: http://127.0.0.1:$Port/mcp"
  Write-Host "Only software on this computer can reach it. Remote Muse cannot connect in local mode."
  Write-Host "Keep Studio open. Ctrl+C stops the bridge."
  & $pythonExe $bridgePy
  exit $LASTEXITCODE
}

$logDir = Join-Path $dir "logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$bridgeOut = Join-Path $logDir "bridge.out.log"
$bridgeErr = Join-Path $logDir "bridge.err.log"
$tunnelOut = Join-Path $logDir "tunnel.out.log"
$tunnelErr = Join-Path $logDir "tunnel.err.log"

# Auto-reconnect failsafe: if the bridge or tunnel dies, restart with
# backoff (5s -> 60s), key unchanged and back on the clipboard, READY
# re-printed (new hostname for Cloudflare; same for ngrok domain).
# Ctrl+C is the only stop.
$backoff = 5
try {
  while ($true) {
    $bridgeProcess = $null
    $tunnelProcess = $null
    try {
      Remove-Item $bridgeOut, $bridgeErr, $tunnelOut, $tunnelErr -ErrorAction SilentlyContinue
      Write-Host "`n== Starting bridge on 127.0.0.1:$Port ==" -ForegroundColor Cyan
      $bridgeProcess = Start-Process $pythonExe -ArgumentList (Quote-ProcessArgs @($bridgePy)) `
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
      if (-not $healthy) { throw "Bridge did not become healthy. Check $bridgeErr" }

      if ($Tunnel -eq "cloudflare") {
        Write-Host "== Starting Cloudflare Quick Tunnel ==" -ForegroundColor Cyan
        Write-Host "No account needed. Hostname changes every restart; ngrok avoids that."
        $tunnelArgs = @("tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:$Port")
        $pattern = "https://[a-z0-9-]+\.trycloudflare\.com"
      } else {
        Write-Host "== Starting ngrok tunnel ==" -ForegroundColor Cyan
        $tunnelArgs = @("http", "$Port", "--log=stdout", "--log-format=json")
        if ($NgrokDomain) { $tunnelArgs += @("--url", "https://$NgrokDomain") }
        $pattern = "https://[a-z0-9.-]+\.ngrok(?:-free)?\.(?:app|dev)"
      }
      $tunnelProcess = Start-Process $tunnelCommand.Source -ArgumentList (Quote-ProcessArgs $tunnelArgs) `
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
      if (-not $url) { throw "Tunnel did not return a URL. Check $tunnelOut and $tunnelErr" }

      # Public self-check before READY: an unauthenticated /health
      # must answer 401 through the tunnel, proving it really reaches
      # the bridge (not a tunnel interstitial / dead origin).
      $reachable = $false
      for ($i = 0; $i -lt 25; $i++) {
        try {
          Invoke-WebRequest -UseBasicParsing -Uri "$url/health" -TimeoutSec 5 `
            -Headers @{ "ngrok-skip-browser-warning" = "1" } | Out-Null
          $reachable = $true; break
        } catch {
          if ($_.Exception.Response -and $_.Exception.Response.StatusCode.value__ -eq 401) {
            $reachable = $true; break
          }
          Start-Sleep -Milliseconds 500
        }
      }
      if (-not $reachable) { throw "Tunnel URL $url did not reach the bridge (public /health check failed)" }

      $hostName = ([Uri]$url).Host
      Write-NoBomText (Join-Path $dir "tunnel-host.txt") $hostName
      $key | Set-Clipboard
      Write-Host "`n============================================================" -ForegroundColor Green
      Write-Host "READY - tell Muse this hostname (not the API key):" -ForegroundColor Green
      Write-Host $hostName -ForegroundColor Green
      Write-Host "Full bridge URL: $url/mcp"
      Write-Host "The API key is on your clipboard for Muse's secure page."
      Write-Host "Keep Studio and this window open. Ctrl+C stops bridge + tunnel."
      Write-Host "If anything disconnects, this script auto-reconnects and re-prints READY."
      Write-Host "============================================================" -ForegroundColor Green
      $backoff = 5

      while (-not $bridgeProcess.HasExited -and -not $tunnelProcess.HasExited) {
        Start-Sleep -Seconds 1
      }
      Write-Host "Bridge or tunnel stopped - auto-reconnecting in ${backoff}s (Ctrl+C to stop)..." -ForegroundColor Yellow
    } catch {
      Write-Host "$($_.Exception.Message)" -ForegroundColor Red
      foreach ($file in @($bridgeErr, $tunnelErr, $tunnelOut)) {
        if (Test-Path $file) { Get-Content $file -Tail 10 }
      }
      Write-Host "Retrying in ${backoff}s (Ctrl+C to stop)..." -ForegroundColor Yellow
    } finally {
      Stop-Tree $tunnelProcess
      Stop-Tree $bridgeProcess
    }
    Start-Sleep -Seconds $backoff
    $backoff = [Math]::Min($backoff * 2, 60)
  }
} finally {
  Remove-Item Env:BRIDGE_API_KEY -ErrorAction SilentlyContinue
  Remove-Item Env:BRIDGE_ALLOW_WRITE -ErrorAction SilentlyContinue
}
