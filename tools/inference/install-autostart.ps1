# Registers per-user autostart of the inference supervisor (no admin rights required).
# Creates a shortcut in the user's Startup folder: the supervisor starts at logon and
# restarts chat/embeddings/reranker if they die.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\inference\install-autostart.ps1
param(
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$startup = [Environment]::GetFolderPath("Startup")
$lnkPath = Join-Path $startup "ViipuriArch-Inference.lnk"
$wrapper = Join-Path $PSScriptRoot "start-supervisor.cmd"

if ($Uninstall) {
    if (Test-Path $lnkPath) {
        Remove-Item $lnkPath -Force
        Write-Host "removed $lnkPath"
    } else {
        Write-Host "autostart shortcut not found"
    }
    exit 0
}

if (-not (Test-Path $wrapper)) { throw "wrapper not found: $wrapper" }

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($lnkPath)
$shortcut.TargetPath = "$env:SystemRoot\System32\cmd.exe"
$shortcut.Arguments = "/c `"$wrapper`""
$shortcut.WorkingDirectory = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
$shortcut.WindowStyle = 7
$shortcut.Description = "Viipuri Arch local inference supervisor (chat/embeddings/reranker)"
$shortcut.Save()

Write-Host "autostart registered: $lnkPath"
Write-Host "logs: $env:LOCALAPPDATA\ViipuriArch\inference.log"
