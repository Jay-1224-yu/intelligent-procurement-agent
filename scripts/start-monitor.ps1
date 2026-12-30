param([switch]$Status)
$ErrorActionPreference = 'Stop'
$projectDirectory = Split-Path -Parent $PSScriptRoot
$pythonExecutable = Join-Path $projectDirectory '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExecutable)) {
    throw 'Project Python was not found at .venv\Scripts\python.exe.'
}
Push-Location -LiteralPath $projectDirectory
try {
    if ($Status) {
        & $pythonExecutable -m scripts.monitor --status
        exit $LASTEXITCODE
    }
    $process = Start-Process -FilePath $pythonExecutable -ArgumentList @('-m', 'scripts.monitor') -WorkingDirectory $projectDirectory -WindowStyle Hidden -PassThru
    Start-Sleep -Milliseconds 800
    if ($process.HasExited) {
        throw 'Monitor exited. Check runtime/monitor/monitor.log; another monitor may already be running.'
    }
    Write-Output "Monitor started in background (launcher PID $($process.Id))."
} finally {
    Pop-Location
}
