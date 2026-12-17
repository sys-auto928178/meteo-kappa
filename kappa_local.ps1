param (
    [int]$DayOffset = 1,
    [switch]$SkipMaps,
    [switch]$SkipAI
)

$ErrorActionPreference = "Stop"

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "🌤️ EXECUTION LOCALE METEO KAPPA (100% AUTONOME)" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$ExportScript = Join-Path $ScriptDir "cnews\scripts\export_all_bulletins.py"

if (-not (Test-Path $ExportScript)) {
    $ExportScript = "C:\Users\grego\Documents\METEO_CLIMAT\meteo-kappa\cnews\scripts\export_all_bulletins.py"
}

$cmdArgs = @("--day-offset", $DayOffset)

if (-not $SkipMaps) {
    $cmdArgs += "--generate-maps"
}

if ($SkipAI) {
    $cmdArgs += "--skip-ai"
    Write-Host "ℹ️ Mode SkipAI active : L'appel API externe est desactive (mise a jour cartes, dates, vigilance et marine uniquement)." -ForegroundColor Yellow
}

Write-Host "Lancement du script d'export..." -ForegroundColor Green
python $ExportScript $cmdArgs
if ($LASTEXITCODE -ne 0) {
    Write-Host "❌ Erreur lors de l'exécution d'export_all_bulletins.py (code $LASTEXITCODE)." -ForegroundColor Red
    exit $LASTEXITCODE
}

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "🎉 FIN DE L'EXECUTION ! Fichier genere dans cnews\AUTOMATISATION.json (+ rapport sur le Bureau)." -ForegroundColor Green
Write-Host "==================================================" -ForegroundColor Cyan
