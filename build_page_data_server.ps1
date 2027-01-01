param(
    [string]$ReleaseName = '',
    [string]$ClientName = '',
    [switch]$SkipArchive
)
$ErrorActionPreference = 'Stop'
$repo = [IO.Path]::GetFullPath($PSScriptRoot)
$python = Join-Path $repo '.build_venv\Scripts\python.exe'
$env:PYTHONUTF8 = '1'
$clientVersion = (& $python -c 'from app_update import APP_VERSION; print(APP_VERSION)').Trim()
if ($LASTEXITCODE -ne 0 -or $clientVersion -notmatch '^[5-9]\.[0-9]\.[0-9]$') { throw 'Use three single digits for the release version, e.g. 5.0.0' }
if (!$ReleaseName) { $ReleaseName = "V${clientVersion}_server" }
if (!$ClientName) { $ClientName = "V$clientVersion" }
foreach ($name in @($ReleaseName, $ClientName)) {
    if ($name -notmatch '^[A-Za-z0-9_.-]+$') { throw 'Invalid output name' }
}
$release = [IO.Path]::GetFullPath((Join-Path $repo "dist\$ReleaseName"))
$work = [IO.Path]::GetFullPath((Join-Path $repo "build\$ReleaseName"))
$client = [IO.Path]::GetFullPath((Join-Path $repo "dist\$ClientName"))
foreach ($target in @($release, $work, $client)) {
    if (!$target.StartsWith($repo + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Output is outside workspace'
    }
}
if ((Test-Path -LiteralPath $release) -or (Test-Path -LiteralPath $work) -or (Test-Path -LiteralPath "$release.zip")) {
    throw 'Server output exists; use a fresh ReleaseName'
}
if (!(Test-Path -LiteralPath (Join-Path $client 'client_version.json'))) { throw 'Build and verify the client first' }
New-Item -ItemType Directory -Path $release, $work, (Join-Path $work 'tmp') | Out-Null
$env:PYTHONUTF8 = '1'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $work 'cache'
$env:TEMP = Join-Path $work 'tmp'
$env:TMP = $env:TEMP
$vc = Join-Path $work 'vc-runtime'
& (Join-Path $repo 'prepare_windows_runtime.ps1') -Destination $vc
& $python -m PyInstaller --noconfirm --clean --onefile --console --name liming_battle_records_server `
    --paths $repo --add-binary "${vc}\*.dll:." --distpath $release `
    --workpath (Join-Path $work 'pyinstaller') --specpath $work (Join-Path $repo 'server\battle_records_server.py')
if ($LASTEXITCODE -ne 0) { throw 'Server build failed' }
foreach ($name in @('start_server.bat', 'README.md', 'server_settings.json')) {
    Copy-Item -LiteralPath (Join-Path (Join-Path $repo 'server') $name) -Destination $release
}
Copy-Item -LiteralPath (Join-Path $repo 'priwiki_character_names.json') -Destination $release
$versionDrop = Join-Path $release 'client_versions'
New-Item -ItemType Directory -Path $versionDrop | Out-Null
$notesDir = Join-Path $release '更新日志'
New-Item -ItemType Directory -Path $notesDir | Out-Null
Get-ChildItem -LiteralPath (Join-Path $repo 'build') -File -Filter 'V*-release-notes.txt' | Where-Object {
    $_.Name -match '^V([5-9]\.[0-9]\.[0-9])-release-notes\.txt$' -and [version]$Matches[1] -le [version]$clientVersion
} | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination $notesDir
}
@"
把每个版本的完整客户端 ZIP 或完整客户端目录放在这里，服务端会在后台自动识别。
当前版本的完整客户端文件名为 V${clientVersion}.zip。
版本号读取 client_version.json；已有版本保留，新加入的最高版本默认发布。
从 V5.0.0.zip 起使用三段版本号，每段都是一位数字，保留末尾的 .0。旧版 V4.45.zip 和 V4.46.45.zip 仍可导入。
复制时可先用 .uploading 后缀，完成后改回 .zip 或目录原名。
目录名可在上级 server_settings.json 的 versions_dir 中修改，修改后重启服务端。
请保留这个目录和上级 updates 中的历史版本。
"@ | Set-Content -LiteralPath (Join-Path $versionDrop '放置各版本完整客户端.txt') -Encoding UTF8
& $python (Join-Path $repo 'server\battle_records_server.py') --publish-data $client --config-data (Join-Path $release 'config_data.json')
if ($LASTEXITCODE -ne 0) { throw 'Public data validation failed' }
foreach ($name in @('team_presets.json', 'battle_quests.json')) {
    Copy-Item -LiteralPath (Join-Path (Join-Path $client 'config') $name) -Destination $release
}
$source = Join-Path $release 'source'
New-Item -ItemType Directory -Path (Join-Path $source 'server') | Out-Null
Copy-Item -LiteralPath (Join-Path $repo 'server\battle_records_server.py') -Destination (Join-Path $source 'server')
foreach ($name in @('config_data_sync.py', 'runtime_support.py', 'preset_sync.py', 'labyrinth_events.py',
                    'labyrinth_guilds.py', 'role_professions.py',
                    'app_update.py', 'update_repository.py', 'build_incremental_update.py', 'server_settings.py', 'version_importer.py')) {
    Copy-Item -LiteralPath (Join-Path $repo $name) -Destination $source
}
@"
V$clientVersion 服务端版本管理与更新日志

客户端完整包使用 V$clientVersion.zip，服务端完整包使用 V${clientVersion}_server.zip。
V5.1.0 起客户端只有多开账户管理.exe 一个入口，请先升级服务端再投放新版客户端。
保留完整版本号中的 .0，继续兼容旧两段版本号的归档、更新与回退。

1. 停止原服务器程序。
2. 替换 liming_battle_records_server.exe，添加 server_settings.json。自定义过的设置先保留。
3. 保留原 data、config_data.json、team_presets.json、battle_quests.json、client_versions 和整个 updates 目录。
4. 使用原来的启动方式重新运行。客户端第26页 → 页面数据 → 检查页面数据。
5. 服务端首页点击“版本更新日志管理”，选择版本、填写日志并保存。
   批量录入时可从随包的“更新日志”目录多选已归档版本的文本文件，也可粘贴按版本分段的日志。
   核对预览后一次保存。未归档版本请先将对应完整客户端放入 client_versions 并等待识别。
   仅服务器本机可访问 http://127.0.0.1:15565/updates。若配置了令牌，保存或转正时需填写令牌。
6. 点击“转为正式版”会将当前版本和版本号更低的已归档测试版一起转正，保留较新的测试版和原安装包。

服务端完整包不附带旧服务器的数据库和版本存档，请保留旧目录。
如原服务器已有自己发布的 config_data.json，请先备份并核对后使用。

将各版本完整客户端 ZIP 或文件夹放入 EXE 旁的 client_versions，服务端会后台自动识别。
目录名可在 server_settings.json 的 versions_dir 中修改；修改后重启服务端。
版本号读取客户端的 client_version.json，同号版本保留原存档，新加入的最高版本自动发布。
不是把服务端包或增量补丁放进去；目录中应当是完整客户端。
更新日志保存在 updates/versions/版本号/notes.json，重启后保留。
缺少客户端当前版本存档时，需使用完整客户端ZIP升级，或补放该旧版原始完整ZIP。

重新发布配置：
liming_battle_records_server.exe --publish-data "客户端目录" --config-data "config_data.json"

Linux / 源码运行可使用 source/server/battle_records_server.py，并显式指定原来的
--db、--presets、--updates 和 --config-data 绝对路径。
"@ | Set-Content -LiteralPath (Join-Path $release '部署说明.txt') -Encoding UTF8
if (!$SkipArchive) {
    Compress-Archive -LiteralPath $release -DestinationPath "$release.zip" -CompressionLevel Optimal
    $hash = (Get-FileHash -LiteralPath "$release.zip" -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash  $ReleaseName.zip" | Set-Content -LiteralPath "$release.zip.sha256" -Encoding ascii
    Write-Host "Server archive: $release.zip"
}
