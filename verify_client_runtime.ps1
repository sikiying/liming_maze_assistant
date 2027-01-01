param(
    [Parameter(Mandatory = $true)][string]$Executable,
    [string]$ReportDirectory
)
$ErrorActionPreference = 'Stop'
$Executable = (Resolve-Path -LiteralPath $Executable).Path
$startedAt = [DateTime]::UtcNow
$process = Start-Process -FilePath $Executable -ArgumentList '--runtime-check' `
    -WorkingDirectory (Split-Path $Executable) -WindowStyle Hidden -PassThru
if (!$process.WaitForExit(90000)) {
    # The runtime check creates only its own OCR worker, tied to this process.
    Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    throw 'Packaged client runtime check timed out.'
}
$process.Refresh()
$reportPath = Join-Path (Split-Path $Executable) "logs\runtime_check_$($process.Id).json"
if (!(Test-Path -LiteralPath $reportPath)) {
    # In optional one-file builds the bootloader PID differs from Python's.
    $reports = @(Get-ChildItem -LiteralPath (Join-Path (Split-Path $Executable) 'logs') `
        -Filter 'runtime_check_*.json' -File -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTimeUtc -ge $startedAt })
    if ($reports.Count -eq 1) { $reportPath = $reports[0].FullName }
}
if ($process.ExitCode -ne 0 -or !(Test-Path -LiteralPath $reportPath)) {
    throw "Packaged client runtime check failed ($($process.ExitCode)); inspect $reportPath and crash_ocr_*.log."
}
$report = Get-Content -LiteralPath $reportPath -Raw -Encoding utf8 | ConvertFrom-Json
if (!$report.ok -or !$report.ocr_worker_stopped -or $report.ocr_text -notmatch '123') {
    throw "Packaged OCR validation failed; inspect $reportPath."
}
Write-Host "Packaged runtime verified: OCR='$($report.ocr_text)', worker stopped."
if ($ReportDirectory) {
    # Keep diagnostics from this check in the build workspace, outside the ZIP.
    # Move only newly generated check files; never touch existing user logs.
    $logDirectory = Join-Path (Split-Path $Executable) 'logs'
    $reportDestination = [System.IO.Path]::GetFullPath($ReportDirectory)
    if ($reportDestination.StartsWith([System.IO.Path]::GetFullPath($logDirectory) + [System.IO.Path]::DirectorySeparatorChar,
            [System.StringComparison]::OrdinalIgnoreCase) -or
        $reportDestination -eq [System.IO.Path]::GetFullPath($logDirectory)) {
        throw 'Runtime reports must be stored outside the packaged log directory.'
    }
    New-Item -ItemType Directory -Path $reportDestination -Force | Out-Null
    Get-ChildItem -LiteralPath $logDirectory -File | Where-Object {
        $_.LastWriteTimeUtc -ge $startedAt -and
        ($_.Name -match '^runtime_check_\d+\.json$' -or $_.Name -match '^crash_(client|ocr)_.*\.log$')
    } | ForEach-Object {
        Move-Item -LiteralPath $_.FullName -Destination (Join-Path $reportDestination $_.Name)
    }
    Write-Host "Runtime reports saved outside package: $reportDestination"
}
