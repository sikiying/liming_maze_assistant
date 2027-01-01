param([string]$PythonExe = "")
$ErrorActionPreference = 'Stop'
$formationRoot = $PSScriptRoot
if (-not $PythonExe) { $PythonExe = Join-Path $formationRoot '.build_venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $PythonExe)) { throw "Python not found: $PythonExe" }
$formationOutput = Join-Path $formationRoot 'dist\client_formation_update'
$formationWork = Join-Path $formationRoot 'build\client_formation_update'
New-Item -ItemType Directory -Force -Path $formationOutput, $formationWork | Out-Null
$env:PYTHONUTF8 = '1'
$env:TCL_LIBRARY = Join-Path $formationRoot '.build_tcl\tcl8.6'
$env:TK_LIBRARY = Join-Path $formationRoot '.build_tcl\tk8.6'
$formationVc = Join-Path $formationWork 'vc-runtime'
& (Join-Path $formationRoot 'prepare_windows_runtime.ps1') -Destination $formationVc
& $PythonExe -m PyInstaller --noconfirm --onedir --windowed --name liming_maze_assistant `
    --paths $formationRoot --distpath $formationOutput --workpath $formationWork --specpath $formationWork `
    --add-binary "${formationVc}\*.dll:." `
    --hidden-import=rapidocr_onnxruntime --hidden-import=onnxruntime.capi._pybind_state `
    --hidden-import=mitmproxy.tools.main --hidden-import=Crypto.Cipher.AES --hidden-import=Crypto.Util.Padding `
    --hidden-import=msgpack --collect-all=rapidocr_onnxruntime --collect-all=mitmproxy --exclude-module=frida `
    (Join-Path $formationRoot 'liming_maze_assistant.py')
if ($LASTEXITCODE -ne 0) { throw 'Client formation update build failed' }
$formationBundle = Join-Path $formationOutput 'liming_maze_assistant'
@'
客户端编队功能更新（2026-10-23）

这是原客户端的程序更新包，须配合已有完整客户端的资源目录使用。
先完全关闭客户端，备份原 liming_maze_assistant.exe 和 _internal。
将本包 liming_maze_assistant.exe 和 _internal 复制到原客户端程序旁，合并覆盖同名文件。
保留原有 config、data、adb、assets、unit、relic_icons、reward_icons 等目录。
本更新包不包含账号、个人配置、战斗记录或证书。

第4页新增“导入编队文件”：选择分析程序导出的 team_presets.json，
核对差异后应用，旧配置会先备份；也可在分析程序中“写入客户端目录”，完成后重启客户端。
导出的 analysis_ 编队在当前角色池不足以按选择框选满五人时，会跳过并尝试下一套方案。
手动指定的分析编队如当前不可用，会回退正常策略；原有手工编队规则保持原行为。

分析编队由若干快速通关阵容合成为共同核心与可替换候选池，
参考耗时是来源阵容的计时中位数，新组合未经计时。
需要按某个属性或难度使用时，先在分析程序筛选，再生成编队。
'@ | Set-Content -LiteralPath (Join-Path $formationBundle '编队更新说明.txt') -Encoding utf8
& (Join-Path $formationRoot 'verify_client_runtime.ps1') -Executable (Join-Path $formationBundle 'liming_maze_assistant.exe') -ReportDirectory (Join-Path $formationWork 'runtime-check')
$formationZip = Join-Path $formationRoot 'dist\client_formation_update.zip'
Compress-Archive -LiteralPath @((Join-Path $formationBundle 'liming_maze_assistant.exe'), (Join-Path $formationBundle '_internal'), (Join-Path $formationBundle '编队更新说明.txt')) -DestinationPath $formationZip -Force
$formationHash = (Get-FileHash -LiteralPath $formationZip -Algorithm SHA256).Hash.ToLowerInvariant()
Set-Content -LiteralPath ($formationZip + '.sha256') -Value ($formationHash + '  client_formation_update.zip') -Encoding ascii
Write-Output "Built: $formationZip"
