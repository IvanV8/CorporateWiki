# Backs up every service database (pg_dump custom format) and the S3 data volume.
# Each dump is verified with pg_restore --list; a manifest with SHA256 is written.
# Usage: .\scripts\backup.ps1 [-OutDir backups] [-Keep 7]
param(
    [string]$OutDir = "backups",
    [int]$Keep = 7,
    [string]$Postgres = "consultant-postgres-1",
    [string]$S3 = "consultant-s3-1"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $root $OutDir
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$target = Join-Path $out $stamp
New-Item -ItemType Directory -Force -Path $target | Out-Null

$databases = @(
    "access", "docs", "chat", "index", "ingest", "audit",
    "dataset", "training", "evaluation", "registry"
)

$manifest = [System.Collections.Generic.List[object]]::new()
$failed = 0

foreach ($db in $databases) {
    $name = "$db.dump"
    $dump = "/tmp/$db.dump"
    Write-Host "dump $db"
    $check = docker exec $Postgres sh -c "pg_dump -U consultant -Fc -d $db -f $dump && pg_restore -l $dump > /dev/null && echo VERIFIED"
    if ($LASTEXITCODE -ne 0 -or $check -notmatch "VERIFIED") {
        Write-Warning "database $db failed"
        $failed++
        continue
    }
    docker cp "${Postgres}:$dump" (Join-Path $target $name) | Out-Null
    docker exec $Postgres rm -f $dump | Out-Null
    $file = Join-Path $target $name
    $manifest.Add([ordered]@{
        kind    = "postgres"
        name    = $db
        file    = $name
        bytes   = (Get-Item $file).Length
        sha256  = (Get-FileHash $file -Algorithm SHA256).Hash.ToLower()
        verified = $true
    })
}

Write-Host "archive s3"
$s3_archive = "/tmp/s3data.tgz"
$check = docker exec $S3 sh -c "tar czf $s3_archive -C /data . && gzip -t $s3_archive && echo VERIFIED"
if ($LASTEXITCODE -ne 0 -or $check -notmatch "VERIFIED") {
    Write-Warning "s3 archive failed"
    $failed++
} else {
    docker cp "${S3}:$s3_archive" (Join-Path $target "s3data.tgz") | Out-Null
    docker exec $S3 rm -f $s3_archive | Out-Null
    $file = Join-Path $target "s3data.tgz"
    $manifest.Add([ordered]@{
        kind    = "s3"
        name    = "data"
        file    = "s3data.tgz"
        bytes   = (Get-Item $file).Length
        sha256  = (Get-FileHash $file -Algorithm SHA256).Hash.ToLower()
        verified = $true
    })
}

$payload = [ordered]@{
    created_at = (Get-Date).ToUniversalTime().ToString("o")
    databases  = $databases
    items      = $manifest
    failed     = $failed
}
$payload | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $target "manifest.json") -Encoding UTF8

# Retention: keep the newest N backup directories.
Get-ChildItem $out -Directory | Sort-Object Name -Descending | Select-Object -Skip $Keep | ForEach-Object {
    Write-Host "prune $($_.Name)"
    Remove-Item $_.FullName -Recurse -Force
}

$total = ($manifest | ForEach-Object { $_.bytes } | Measure-Object -Sum).Sum
Write-Host ("backup {0}: {1} objects, {2:N1} MB, failed={3}" -f $stamp, $manifest.Count, ($total / 1MB), $failed)
if ($failed -gt 0) { exit 1 }
