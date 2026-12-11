# Starts (or verifies) the local inference servers via the supervisor.
# Kept for compatibility: the supervisor is the single owner of llama-server processes.
param(
    [int]$TimeoutSeconds = 90
)

$supervisor = Join-Path $PSScriptRoot "inference-supervisor.ps1"
if (-not (Test-Path $supervisor)) { throw "supervisor not found: $supervisor" }

Write-Host "ensuring inference servers via supervisor..."
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $supervisor -Once

$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
$ports = @(8093, 8094, 8095)
while ((Get-Date) -lt $deadline) {
    $states = foreach ($port in $ports) {
        try {
            $code = (Invoke-WebRequest -Uri "http://127.0.0.1:$port/health" -TimeoutSec 3 -UseBasicParsing).StatusCode
        } catch {
            $code = "down"
        }
        [pscustomobject]@{ Port = $port; Health = $code }
    }
    if (-not ($states | Where-Object { $_.Health -ne 200 })) {
        $states | Format-Table -AutoSize | Out-String | Write-Host
        exit 0
    }
    Start-Sleep -Seconds 3
}

$states | Format-Table -AutoSize | Out-String | Write-Host
Write-Warning "not all servers are healthy; see .local-checks/inference-supervisor.log"
exit 1
