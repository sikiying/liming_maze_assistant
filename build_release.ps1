param(
    [string]$ReleaseName = 'liming_maze_assistant_V4.46.4_20261112',
    [string]$ReleaseDate = '2026-11-12'
)
$ErrorActionPreference = 'Stop'
$repo = [IO.Path]::GetFullPath($PSScriptRoot)
if ($ReleaseName -notmatch '^[A-Za-z0-9_.-]+$' -or $ReleaseDate -notmatch '^\d{4}-\d{2}-\d{2}$') { throw 'Invalid release name or date' }
foreach ($suffix in @('', '_client', '_server', '_analysis', '_full')) {
    $target = [IO.Path]::GetFullPath((Join-Path $repo "dist\$ReleaseName$suffix"))
    if (!$target.StartsWith($repo + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw 'Output outside workspace' }
    if ((Test-Path -LiteralPath $target) -or (Test-Path -LiteralPath "$target.zip") -or (Test-Path -LiteralPath "$target.zip.sha256")) {
        throw "Output already exists; use a fresh ReleaseName: $target"
    }
}
$python = Join-Path $repo '.build_venv\Scripts\python.exe'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$clientName = 'V' + (& $python -c 'from app_update import APP_VERSION; print(APP_VERSION)').Trim()
& (Join-Path $repo 'build_multi_account_client.ps1') -ReleaseName $clientName -SkipArchive -AllowMissingCatalogThumbnails
& (Join-Path $repo 'build_page_data_server.ps1') -ReleaseName "${ReleaseName}_server" -ClientName $clientName -SkipArchive
& (Join-Path $repo 'build_battle_analysis.ps1') -PythonExe $python -ReleaseName "${ReleaseName}_analysis" -SkipArchive
& $python (Join-Path $repo 'assemble_latest_release.py') --release-name $ReleaseName --date $ReleaseDate
if ($LASTEXITCODE -ne 0) { throw 'Complete release assembly or verification failed' }
Write-Host "Latest full release: dist\${ReleaseName}_full.zip"
