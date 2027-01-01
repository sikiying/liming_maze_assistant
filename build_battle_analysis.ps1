param(
    [string]$PythonExe = "",
    [string]$ReleaseName = 'battle_analysis_windows',
    [switch]$SkipArchive
)
$ErrorActionPreference = "Stop"
$analysisRoot = $PSScriptRoot
if (-not $PythonExe) { $PythonExe = Join-Path $analysisRoot ".build_venv\Scripts\python.exe" }
if (-not (Test-Path -LiteralPath $PythonExe)) { throw "Python not found: $PythonExe" }
if ($ReleaseName -notmatch '^[A-Za-z0-9_.-]+$') { throw 'Invalid analysis release name' }
$analysisOutput = Join-Path $analysisRoot "dist\$ReleaseName"
$analysisWork = Join-Path $analysisRoot "build\$ReleaseName"
if ($ReleaseName -ne 'battle_analysis_windows' -and ((Test-Path -LiteralPath $analysisOutput) -or (Test-Path -LiteralPath $analysisWork))) {
    throw 'Analysis output already exists; choose a new ReleaseName'
}
New-Item -ItemType Directory -Force -Path $analysisOutput, $analysisWork | Out-Null
$analysisTcl = Join-Path $analysisRoot ".build_tcl\tcl8.6"
$analysisTk = Join-Path $analysisRoot ".build_tcl\tk8.6"
if (Test-Path -LiteralPath $analysisTcl) { $env:TCL_LIBRARY = $analysisTcl }
if (Test-Path -LiteralPath $analysisTk) { $env:TK_LIBRARY = $analysisTk }
$env:PYTHONUTF8 = '1'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $analysisWork 'cache'
$analysisVc = Join-Path $analysisWork 'vc-runtime'
& (Join-Path $analysisRoot 'prepare_windows_runtime.ps1') -Destination $analysisVc
& $PythonExe -m PyInstaller --noconfirm --clean --onefile --windowed --name liming_battle_analysis --add-binary "${analysisVc}\*.dll:." --paths $analysisRoot --distpath $analysisOutput --workpath $analysisWork --specpath $analysisWork (Join-Path $analysisRoot "battle_analysis_app.py")
if ($LASTEXITCODE -ne 0) { throw "Analysis executable build failed" }
Copy-Item -LiteralPath (Join-Path $analysisRoot "priwiki_character_names.json") -Destination $analysisOutput -Force
New-Item -ItemType Directory -Force -Path (Join-Path $analysisOutput "config") | Out-Null
Copy-Item -LiteralPath (Join-Path $analysisRoot "config\battle_quests.json") -Destination (Join-Path $analysisOutput "config") -Force
Copy-Item -LiteralPath (Join-Path $analysisRoot "config\battle_analysis_units.json") -Destination (Join-Path $analysisOutput "config") -Force
Copy-Item -LiteralPath (Join-Path $analysisRoot "config\battle_analysis_quest_times.json") -Destination (Join-Path $analysisOutput "config") -Force
Copy-Item -LiteralPath (Join-Path $analysisRoot "BATTLE_ANALYSIS_README.md") -Destination $analysisOutput -Force
$analysisZip = Join-Path $analysisRoot "dist\$ReleaseName.zip"
if ($SkipArchive) {
    Write-Output "Built analysis: $analysisOutput"
    return
}
# Explicit file allowlist excludes local caches, credentials and custom config.
$analysisZipScript = @'
import sys, zipfile
from pathlib import Path
root, target = Path(sys.argv[1]), Path(sys.argv[2])
files = ('liming_battle_analysis.exe', 'priwiki_character_names.json',
         'config/battle_quests.json', 'config/battle_analysis_units.json',
         'config/battle_analysis_quest_times.json', 'BATTLE_ANALYSIS_README.md')
with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
    for name in files:
        archive.write(root / name, name)
'@
& $PythonExe -c $analysisZipScript $analysisOutput $analysisZip
if ($LASTEXITCODE -ne 0) { throw "Analysis archive packaging failed" }
$analysisHash = (Get-FileHash -LiteralPath $analysisZip -Algorithm SHA256).Hash.ToLowerInvariant()
Set-Content -LiteralPath ($analysisZip + ".sha256") -Value ($analysisHash + "  " + [IO.Path]::GetFileName($analysisZip)) -Encoding ascii
Write-Output "Built: $analysisZip"
