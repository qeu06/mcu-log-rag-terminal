param(
    [switch]$CopyLocalKnowledge
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PyInstaller = Join-Path $ProjectRoot ".venv\Scripts\pyinstaller.exe"

if (-not (Test-Path $PyInstaller)) {
    throw "未找到 $PyInstaller，请先在 .venv 中安装 pyinstaller。"
}

Push-Location $ProjectRoot
try {
    Write-Host "[1/3] Running PyInstaller build (mcu_terminal.spec)..." -ForegroundColor Cyan
    & $PyInstaller --noconfirm --clean "mcu_terminal.spec"
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller exited with code $LASTEXITCODE"
    }

    $DistDir = Join-Path $ProjectRoot "dist\MCU_RAG_Terminal"
    $ExePath = Join-Path $DistDir "MCU_RAG_Terminal.exe"
    if (-not (Test-Path $ExePath)) {
        throw "Build succeeded but executable missing: $ExePath"
    }

    if ($CopyLocalKnowledge) {
        $SrcDb = Join-Path $ProjectRoot "knowledge\knowledge.db"
        $SrcModels = Join-Path $ProjectRoot "knowledge\models"
        $DstKnowledge = Join-Path $DistDir "knowledge"
        New-Item -ItemType Directory -Force -Path $DstKnowledge | Out-Null
        if (Test-Path $SrcDb) {
            Copy-Item $SrcDb (Join-Path $DstKnowledge "knowledge.db") -Force
        }
        if (Test-Path $SrcModels) {
            Copy-Item $SrcModels (Join-Path $DstKnowledge "models") -Recurse -Force
        }
        Write-Host "Copied local knowledge index (excluding llm_config.json API key)." -ForegroundColor Yellow
    }

    Write-Host "[2/3] Running frozen executable smoke test..." -ForegroundColor Cyan
    $SmokeOut = Join-Path $env:TEMP "mcu_rag_smoke_result.txt"
    if (Test-Path $SmokeOut) { Remove-Item $SmokeOut -Force }
    $proc = Start-Process -FilePath $ExePath -ArgumentList "--smoke-test", "`"$SmokeOut`"" -Wait -PassThru
    if ($proc.ExitCode -ne 0 -or -not (Test-Path $SmokeOut)) {
        $RuntimeLog = Join-Path $DistDir "logs\desktop_runtime.log"
        if (Test-Path $RuntimeLog) {
            Write-Host "Runtime log:" -ForegroundColor Red
            Get-Content $RuntimeLog | Write-Host
        }
        throw "Smoke test failed (exit=$($proc.ExitCode))"
    }
    $SmokeContent = Get-Content $SmokeOut -Raw
    Remove-Item $SmokeOut -Force
    Write-Host $SmokeContent -ForegroundColor Green

    $TotalBytes = (Get-ChildItem -Path $DistDir -Recurse -File | Measure-Object -Property Length -Sum).Sum
    $TotalMB = [math]::Round($TotalBytes / 1MB, 1)
    Write-Host "[3/3] Standalone package ready: $ExePath (Folder size: ${TotalMB} MB)" -ForegroundColor Green
}
finally {
    Pop-Location
}
