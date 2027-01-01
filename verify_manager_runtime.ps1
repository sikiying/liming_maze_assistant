param(
    [Parameter(Mandatory = $true)][string]$Executable,
    [Parameter(Mandatory = $true)][string]$ReportDirectory
)
$ErrorActionPreference = 'Stop'
$Executable = (Resolve-Path -LiteralPath $Executable).Path
$startedAt = [DateTime]::UtcNow
$managerProcess = Start-Process -FilePath $Executable -ArgumentList '--manager-runtime-check' `
    -WorkingDirectory (Split-Path $Executable) -WindowStyle Hidden -PassThru
if (!$managerProcess.WaitForExit(60000)) {
    Stop-Process -Id $managerProcess.Id -Force -ErrorAction SilentlyContinue
    throw 'Account manager runtime check timed out'
}
$managerProcess.Refresh()
$logDirectory = Join-Path (Split-Path $Executable) 'logs'
$reports = @(Get-ChildItem -LiteralPath $logDirectory -Filter 'manager_runtime_check_*.json' -File |
    Where-Object { $_.LastWriteTimeUtc -ge $startedAt })
if ($managerProcess.ExitCode -ne 0 -or $reports.Count -ne 1) {
    throw 'Account manager runtime check failed; inspect manager runtime logs'
}
$report = Get-Content -LiteralPath $reports[0].FullName -Raw -Encoding UTF8 | ConvertFrom-Json
if (!$report.ok -or !$report.save_before_launch -or !$report.changes_require_save -or
    !$report.add_local_account_available -or !$report.new_account_selected -or !$report.no_game_or_ocr_engine_loaded -or
    !$report.six_account_controls -or !$report.clear_proxy_button -or !$report.decision_source_toggle -or
    !$report.pause_and_window_toggles -or !$report.manager_waits_for_assistants -or
    !$report.account_tickets_column -or !$report.account_tickets_refresh -or
    !$report.update_installer_available -or !$report.update_installer_prepare) {
    throw 'Account manager startup or save-before-launch verification failed'
}
$reportDestination = [IO.Path]::GetFullPath($ReportDirectory)
if ($reportDestination -eq [IO.Path]::GetFullPath($logDirectory) -or
    $reportDestination.StartsWith([IO.Path]::GetFullPath($logDirectory) + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Manager runtime reports must be stored outside packaged logs'
}
New-Item -ItemType Directory -Path $reportDestination -Force | Out-Null
Get-ChildItem -LiteralPath $logDirectory -File | Where-Object {
    $_.LastWriteTimeUtc -ge $startedAt -and
    ($_.Name -match '^manager_runtime_check_\d+\.json$' -or $_.Name -match '^crash_manager_.*\.log$')
} | ForEach-Object {
    Move-Item -LiteralPath $_.FullName -Destination (Join-Path $reportDestination $_.Name)
}
Write-Host 'Packaged account manager verified: saved profiles, account controls, shutdown and update preparation.'
