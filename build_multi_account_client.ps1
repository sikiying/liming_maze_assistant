param(
    [string]$ReleaseName = '',
    [string]$ConfigSource = '',
    [ValidateSet('stable', 'beta')][string]$Channel = 'beta',
    [switch]$SkipArchive,
    [switch]$AllowMissingCatalogThumbnails
)
$ErrorActionPreference = 'Stop'
$repo = [System.IO.Path]::GetFullPath($PSScriptRoot)
$configSourceRoot = if ($ConfigSource) { [System.IO.Path]::GetFullPath($ConfigSource) } else { $repo }
if (!(Test-Path -LiteralPath (Join-Path $configSourceRoot 'config') -PathType Container)) { throw 'Config source directory is missing' }
$python = Join-Path $repo '.build_venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) { throw 'Build Python is missing' }
$lanlyRoot = Join-Path $repo 'integrations\lanly109'
foreach ($lanlyFile in @('labyrinth_server.exe', 'models\transformer.onnx', 'models\metadata.json',
    'models\critic.onnx', 'models\manifest.json', 'data\game_catalog.json', 'LICENSE',
    'UPSTREAM_VERSION.json', 'UPSTREAM_SOURCE_v1.1.zip')) {
    if (!(Test-Path -LiteralPath (Join-Path $lanlyRoot $lanlyFile) -PathType Leaf)) {
        throw "Lanly109 runtime is incomplete: $lanlyFile"
    }
}
$env:PYTHONUTF8 = '1'
& $python -B -c 'from pathlib import Path; import sys; from lanly_runtime import _verify_models; _verify_models(Path(sys.argv[1]))' $lanlyRoot
if ($LASTEXITCODE -ne 0) { throw 'Lanly109 runtime verification failed' }
$lanlyVersion = Get-Content -LiteralPath (Join-Path $lanlyRoot 'UPSTREAM_VERSION.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($lanlyVersion.source_archive -ne 'UPSTREAM_SOURCE_v1.1.zip' -or
    (Get-FileHash -LiteralPath (Join-Path $lanlyRoot 'UPSTREAM_SOURCE_v1.1.zip') -Algorithm SHA256).Hash -ne $lanlyVersion.source_archive_sha256) {
    throw 'Lanly109 corresponding source verification failed'
}
$clientVersion = (& $python -c 'from app_update import APP_VERSION; print(APP_VERSION)').Trim()
if ($LASTEXITCODE -ne 0 -or $clientVersion -notmatch '^[5-9]\.[0-9]\.[0-9]$') { throw 'Use three single digits for the release version, e.g. 5.0.0' }
if (!$ReleaseName) { $ReleaseName = "V$clientVersion" }
$archivePath = Join-Path $repo "dist\V$clientVersion.zip"
$managerName = '多开账户管理'
if ($ReleaseName -notmatch '^[A-Za-z0-9_.-]+$') { throw 'Invalid release folder name' }
$release = [System.IO.Path]::GetFullPath((Join-Path $repo "dist\$ReleaseName"))
$work = [System.IO.Path]::GetFullPath((Join-Path $repo "build\$ReleaseName"))
foreach ($target in @($release, $work)) {
    if (!$target.StartsWith($repo + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Build path is outside the workspace: $target"
    }
    if (Test-Path -LiteralPath $target) { throw "Build output exists; choose a new ReleaseName: $target" }
}
if (Test-Path -LiteralPath $archivePath) { throw 'Archive already exists; use a new application version' }
New-Item -ItemType Directory -Path $release, $work, (Join-Path $work 'tmp') | Out-Null
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $work 'cache'
$env:TEMP = Join-Path $work 'tmp'
$env:TMP = $env:TEMP
$env:TCL_LIBRARY = Join-Path $repo '.build_tcl\tcl8.6'
$env:TK_LIBRARY = Join-Path $repo '.build_tcl\tk8.6'
$stage = Join-Path $work 'dist'
$vc = Join-Path $work 'vc-runtime'
& (Join-Path $repo 'prepare_windows_runtime.ps1') -Destination $vc
# Keep the runtime reproducible. Project modules and version information
# are distributed separately and do not need a new launcher per version.
$env:LIMING_BUILD_VC = $vc
$env:PYTHONHASHSEED = '0'
$env:SOURCE_DATE_EPOCH = '1735689600'
& $python -m PyInstaller --noconfirm --clean --distpath $stage --workpath (Join-Path $work 'pyinstaller') `
    (Join-Path $repo 'desktop_client.spec')
if ($LASTEXITCODE -ne 0) { throw 'Shared desktop build failed' }
Get-ChildItem -LiteralPath (Join-Path $stage $managerName) -Force | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination $release -Recurse
}
foreach ($name in @('adb', 'assets', 'relic_icons', 'reward_icons', 'unit')) {
    Copy-Item -LiteralPath (Join-Path $repo $name) -Destination (Join-Path $release $name) -Recurse
}
# Keep the sidecar under the already-managed directory so older updaters can
# validate and install it before their own allowlist has been upgraded.
Copy-Item -LiteralPath (Join-Path $repo 'integrations') -Destination (Join-Path $release '_internal\integrations') -Recurse
Copy-Item -LiteralPath (Join-Path $repo 'LANLY_DECISION_README.md') -Destination (Join-Path $release '_internal\LANLY_DECISION_README.md')
foreach ($name in @('priwiki_character_names.json', 'labyrinth_mitm_addon.py', 'labyrinth_handoff.py',
    'labyrinth_battle_records.py', 'labyrinth_progress.py', 'labyrinth_protocol.py', 'labyrinth_shop.py',
    'labyrinth_api_test.py', 'labyrinth_guilds.py', 'game_login_import.py', 'game_servers.py', 'native_credentials.py',
    'runtime_support.py', 'multi_instance.py', 'THIRD_PARTY_NOTICES_NATIVE.txt', 'UPDATE_README.md',
    'MULTI_ACCOUNT_README.md', 'MULTI_INSTANCE_STABILITY_VALIDATION.txt')) {
    Copy-Item -LiteralPath (Join-Path $repo $name) -Destination $release
}
$configArguments = @((Join-Path $repo 'release_config.py'), '--source', $configSourceRoot, '--client', $release)
if ($AllowMissingCatalogThumbnails) { $configArguments += '--allow-missing-catalog-thumbnails' }
& $python @configArguments
if ($LASTEXITCODE -ne 0) { throw 'Portable configuration validation failed' }
& $python -c 'import sys; from app_update import write_version; write_version(sys.argv[1], channel=sys.argv[2])' $release $Channel
if ($LASTEXITCODE -ne 0) { throw 'Version metadata generation failed' }
& (Join-Path $repo 'verify_client_runtime.ps1') -Executable (Join-Path $release "$managerName.exe") `
    -ReportDirectory (Join-Path $work 'runtime-check')
& (Join-Path $repo 'verify_manager_runtime.ps1') -Executable (Join-Path $release "$managerName.exe") `
    -ReportDirectory (Join-Path $work 'manager-runtime-check')
& $python -c 'import sys; from pathlib import Path; from release_config import validate_release_config; print(validate_release_config(Path(sys.argv[1])))' $release
if ($LASTEXITCODE -ne 0) { throw 'Final release validation failed' }
Write-Host "Client: $release"
if (!$SkipArchive) {
    Compress-Archive -LiteralPath $release -DestinationPath $archivePath -CompressionLevel Optimal
    $hash = (Get-FileHash -LiteralPath $archivePath -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash  $([IO.Path]::GetFileName($archivePath))" | Set-Content -LiteralPath "$archivePath.sha256" -Encoding ascii
    Write-Host "Archive: $archivePath"
}
