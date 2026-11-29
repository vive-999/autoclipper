# AutoClipper - run on your own Windows PC.
# Usage (PowerShell, inside the autoclipper folder):
#   .\run_local.ps1            -> plan + post next Short(s) + Telegram report  (same as GitHub run)
#   .\run_local.ps1 preview    -> render the next 3 Shorts into .\output\ WITHOUT posting
#   .\run_local.ps1 plan       -> only find highlights
#
# It pulls the latest progress from GitHub first and pushes it back afterwards,
# so your PC and the GitHub schedule never post the same clip twice.

param([string]$Command = "ci")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "==> Syncing with GitHub..." -ForegroundColor Cyan
git pull --rebase --autostash -q

if (-not $env:TELEGRAM_BOT_TOKEN) {
    Write-Host "(Telegram not set on this PC - report will only print here. See README 'Run on your PC'.)" -ForegroundColor Yellow
}

if ($Command -eq "preview") {
    python run.py preview -n 3
    Write-Host "==> Open the output folder to watch the Shorts." -ForegroundColor Green
    explorer.exe (Join-Path $PSScriptRoot "output")
} else {
    python run.py $Command
}

Write-Host "==> Saving progress to GitHub..." -ForegroundColor Cyan
git add autoclipper.db
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
    git commit -q -m "Local run $(Get-Date -Format 'yyyy-MM-dd HH:mm') IST"
    git pull --rebase -q -X theirs
    git push -q
    Write-Host "==> Done and synced." -ForegroundColor Green
} else {
    Write-Host "==> Nothing new to save." -ForegroundColor Green
}
