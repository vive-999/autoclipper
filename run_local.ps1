# AutoClipper - run on your own Windows PC.
# Usage (PowerShell, inside the autoclipper folder):
#   .\run_local.ps1 schedule <link>                 -> clip a stream and schedule all Shorts on YouTube (10/day)
#   .\run_local.ps1 schedule <link> --per-day 6     -> same, 6 per day
#   .\run_local.ps1 schedule <link> --clips 50      -> take up to 50 clips from that stream
#   .\run_local.ps1 schedule <link> --clips 4 --every 30  -> 4 clips, one every 30 minutes
#   .\run_local.ps1 schedule                        -> upload clips left over (e.g. after a daily upload limit)
#   .\run_local.ps1 preview                         -> render the next 3 Shorts into .\output\ WITHOUT posting
#   .\run_local.ps1 schedule <link> --clips 12 --spread 24  -> 12 clips spread over 24h at random times
#   .\run_local.ps1                                 -> post next Short now + Telegram report
#   .\run_local.ps1 schedule <link> --only youtube  -> YouTube only (no Instagram copy)
#   .\run_local.ps1 schedule <link> --only instagram -> Instagram Reels only (nothing on YouTube)
#   .\run_local.ps1 schedule <link> --music <youtube song link>  -> Instagram copies get that song underneath
#   .\run_local.ps1 schedule <link> --music music --music-volume 0.3 -> random song from .\music folder
#
# It pulls the latest progress from GitHub first and pushes it back afterwards,
# so your PC and GitHub always agree on what was already posted.

$Command = "ci"
$Rest = @()
if ($args.Count -gt 0) { $Command = $args[0]; if ($args.Count -gt 1) { $Rest = $args[1..($args.Count - 1)] } }
Set-Location $PSScriptRoot

Write-Host "==> Syncing with GitHub..." -ForegroundColor Cyan
git pull --rebase --autostash -q

if (-not $env:TELEGRAM_BOT_TOKEN) {
    Write-Host "(Telegram not set on this PC - report will only print here. See README 'Run on your PC'.)" -ForegroundColor Yellow
}

if ($Command -eq "preview") {
    python run.py preview -n 3 @Rest
    Write-Host "==> Open the output folder to watch the Shorts." -ForegroundColor Green
    explorer.exe (Join-Path $PSScriptRoot "output")
} else {
    python run.py $Command @Rest
}

Write-Host "==> Saving progress to GitHub..." -ForegroundColor Cyan
git add autoclipper.db
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
    git commit -q -m "Local $Command $(Get-Date -Format 'yyyy-MM-dd HH:mm') IST"
    git pull --rebase -q -X theirs
    git push -q
    Write-Host "==> Done and synced." -ForegroundColor Green
} else {
    Write-Host "==> Nothing new to save." -ForegroundColor Green
}
