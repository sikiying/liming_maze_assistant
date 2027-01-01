@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

set "APP_NAME=liming_maze_assistant"
set "ROOT=%~dp0"
set "PYTHON_EXE="
set "BUILD_MODE=onedir"
set "SKIP_INSTALL=0"
set "PIP_CACHE_DIR=%ROOT%.build_pip_cache"
set "TEMP=%ROOT%.build_tmp"
set "TMP=%ROOT%.build_tmp"

if /I "%~1"=="--onefile" set "BUILD_MODE=onefile"
if /I "%~1"=="--onedir" set "BUILD_MODE=onedir"
if /I "%~1"=="--skip-install" set "SKIP_INSTALL=1"
if /I "%~2"=="--skip-install" set "SKIP_INSTALL=1"
if /I "%~1"=="--help" goto :help

rem Prefer the project's known Python, then a local virtual environment, then PATH.
if defined LIMING_PYTHON_EXE if exist "%LIMING_PYTHON_EXE%" set "PYTHON_EXE=%LIMING_PYTHON_EXE%"
if not defined PYTHON_EXE if exist "%USERPROFILE%\.pyenv\pyenv-win\versions\3.11.0\python.exe" set "PYTHON_EXE=%USERPROFILE%\.pyenv\pyenv-win\versions\3.11.0\python.exe"
if not defined PYTHON_EXE if exist "%ROOT%.venv\Scripts\python.exe" set "PYTHON_EXE=%ROOT%.venv\Scripts\python.exe"
if not defined PYTHON_EXE for /f "delims=" %%P in ('where python 2^>nul') do if not defined PYTHON_EXE set "PYTHON_EXE=%%P"

if not defined PYTHON_EXE goto :python_missing
if not exist "%ROOT%liming_maze_assistant.py" goto :source_missing
if not exist "%ROOT%requirements.txt" goto :requirements_missing
if not exist "%PIP_CACHE_DIR%" mkdir "%PIP_CACHE_DIR%" >nul 2>&1
if not exist "%TEMP%" mkdir "%TEMP%" >nul 2>&1

rem Build in a local virtual environment so admin rights are not required.
if exist "%ROOT%.build_venv\Scripts\python.exe" goto :use_build_venv
if "%SKIP_INSTALL%"=="1" goto :python_ready
echo [INFO] Creating local build environment
"%PYTHON_EXE%" -m venv "%ROOT%.build_venv"
if errorlevel 1 goto :failed
:use_build_venv
set "PYTHON_EXE=%ROOT%.build_venv\Scripts\python.exe"
:python_ready
"%PYTHON_EXE%" -c "import sys; print(sys.base_prefix)" > "%TEMP%\python_base.txt"
if errorlevel 1 goto :python_missing
set /p "PYTHON_BASE=" < "%TEMP%\python_base.txt"
if not defined PYTHON_BASE goto :python_missing
if not exist "%ROOT%.build_tcl\tcl8.6\init.tcl" xcopy "%PYTHON_BASE%\tcl\tcl8.6" "%ROOT%.build_tcl\tcl8.6\" /E /I /Y /Q >nul
if not exist "%ROOT%.build_tcl\tk8.6\tk.tcl" xcopy "%PYTHON_BASE%\tcl\tk8.6" "%ROOT%.build_tcl\tk8.6\" /E /I /Y /Q >nul
set "TCL_LIBRARY=%ROOT%.build_tcl\tcl8.6"
set "TK_LIBRARY=%ROOT%.build_tcl\tk8.6"
echo [INFO] Python: %PYTHON_EXE%
echo [INFO] Mode: %BUILD_MODE%

if "%SKIP_INSTALL%"=="1" goto :check_tools
echo [1/5] Install or update project dependencies
"%PYTHON_EXE%" -m pip install --disable-pip-version-check --no-cache-dir --upgrade pip
if errorlevel 1 goto :failed
"%PYTHON_EXE%" -m pip install --disable-pip-version-check --no-cache-dir --prefer-binary -r "%ROOT%requirements.txt"
if errorlevel 1 goto :failed

:check_tools
echo [2/5] Check PyInstaller
"%PYTHON_EXE%" -m PyInstaller --version >nul 2>&1
if not errorlevel 1 goto :prepare
if "%SKIP_INSTALL%"=="1" (
    echo [ERROR] PyInstaller is missing. Run without --skip-install.
    goto :failed
)
"%PYTHON_EXE%" -m pip install --disable-pip-version-check --no-cache-dir --upgrade pyinstaller
if errorlevel 1 goto :failed

:prepare
set "DIST_ROOT=%ROOT%dist\%APP_NAME%_%BUILD_MODE%"
set "WORK_ROOT=%ROOT%build\pyinstaller_%BUILD_MODE%"
if exist "%DIST_ROOT%" rmdir /s /q "%DIST_ROOT%"
if exist "%WORK_ROOT%" rmdir /s /q "%WORK_ROOT%"
mkdir "%DIST_ROOT%" >nul 2>&1
mkdir "%WORK_ROOT%" >nul 2>&1
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%prepare_windows_runtime.ps1" -Destination "%WORK_ROOT%\vc-runtime"
if errorlevel 1 goto :failed

echo [3/5] Build standalone EXE with Python, OpenCV, OCR and proxy runtime
"%PYTHON_EXE%" -m PyInstaller --noconfirm --clean --%BUILD_MODE% --windowed --name "%APP_NAME%" --distpath "%DIST_ROOT%" --workpath "%WORK_ROOT%" --specpath "%WORK_ROOT%" --add-binary "%WORK_ROOT%\vc-runtime\*.dll:." --add-data "%ROOT%apply_incremental_update.ps1:." --hidden-import=rapidocr_onnxruntime --hidden-import=onnxruntime.capi._pybind_state --hidden-import=mitmproxy.tools.main --hidden-import=Crypto.Cipher.AES --hidden-import=Crypto.Util.Padding --hidden-import=msgpack --collect-all=rapidocr_onnxruntime --collect-all=mitmproxy --exclude-module=frida "%ROOT%liming_maze_assistant.py"
if errorlevel 1 goto :failed

if /I "%BUILD_MODE%"=="onedir" (
    set "PACKAGE_DIR=%DIST_ROOT%\%APP_NAME%"
) else (
    set "PACKAGE_DIR=%DIST_ROOT%"
)
if not exist "%PACKAGE_DIR%\%APP_NAME%.exe" (
    echo [ERROR] PyInstaller did not create: %PACKAGE_DIR%\%APP_NAME%.exe
    goto :failed
)

echo [4/5] Copy external runtime resources and proxy scripts
for %%D in (adb assets relic_icons reward_icons unit) do (
    if exist "%ROOT%%%D" xcopy "%ROOT%%%D" "%PACKAGE_DIR%\%%D\" /E /I /Y /Q >nul
)
REM CA private keys stay in the local user profile and are never bundled.
if not exist "%PACKAGE_DIR%\data\instances" mkdir "%PACKAGE_DIR%\data\instances" >nul 2>&1
if exist "%ROOT%priwiki_character_names.json" copy /Y "%ROOT%priwiki_character_names.json" "%PACKAGE_DIR%" >nul

rem The addon is loaded by the embedded mitmdump child as a normal Python file.
rem Its two protocol helpers therefore stay beside the EXE instead of being hidden
rem inside the main bundle.
for %%F in (labyrinth_mitm_addon.py labyrinth_handoff.py labyrinth_battle_records.py labyrinth_progress.py labyrinth_protocol.py labyrinth_shop.py labyrinth_api_test.py game_login_import.py game_servers.py native_credentials.py NATIVE_ONLY_VALIDATION.txt NATIVE_HUAWEI_LOGIN_VALIDATION.txt) do (
    if exist "%ROOT%%%F" copy /Y "%ROOT%%%F" "%PACKAGE_DIR%" >nul
)
if exist "%ROOT%THIRD_PARTY_NOTICES_NATIVE.txt" copy /Y "%ROOT%THIRD_PARTY_NOTICES_NATIVE.txt" "%PACKAGE_DIR%" >nul
"%PYTHON_EXE%" "%ROOT%release_config.py" --source "%ROOT%." --client "%PACKAGE_DIR%"
if errorlevel 1 goto :failed
if not exist "%PACKAGE_DIR%\labyrinth_battle_records.py" goto :failed
"%PYTHON_EXE%" -c "from app_update import write_version; import sys; write_version(sys.argv[1])" "%PACKAGE_DIR%"
if errorlevel 1 goto :failed
copy /Y "%ROOT%UPDATE_README.md" "%PACKAGE_DIR%" >nul
if not exist "%PACKAGE_DIR%\config\battle_records.json" goto :failed
rem This is the client package.  The dashboard server is built separately by
rem server\build_server.bat and must never be copied into this output.
if exist "%PACKAGE_DIR%\server" rmdir /s /q "%PACKAGE_DIR%\server"
if exist "%PACKAGE_DIR%\battle_records_server.py" del /q "%PACKAGE_DIR%\battle_records_server.py"

>"%PACKAGE_DIR%\run_info.txt" echo This is the desktop client package. It uploads successful EX/Boss records; the dashboard server is packaged separately.
>>"%PACKAGE_DIR%\run_info.txt" echo Double-click %APP_NAME%.exe to start. The adb, assets, config, relic_icons, reward_icons, unit and data folders are external runtime resources.
>>"%PACKAGE_DIR%\run_info.txt" echo HTTPS proxy CA stays in the user's .liming_maze_assistant\certificates\mitmproxy directory; the desktop verifies and restores the public CA through ADB when starting the proxy.
>>"%PACKAGE_DIR%\run_info.txt" echo Page 23 uses native game login and labyrinth APIs to select openings, then restarts the game for session handoff. Use the persistent HTTPS certificate proxy for subsequent responses.
>>"%PACKAGE_DIR%\run_info.txt" echo Keep the _internal folder beside the EXE in folder mode. This avoids extracting native runtimes to a temporary _MEI directory.
>>"%PACKAGE_DIR%\run_info.txt" echo Native crash reports are saved to logs\crash_*.log. OCR runs in a separate worker and reuses its models.
>>"%PACKAGE_DIR%\run_info.txt" echo You can replace configuration and resources without rebuilding the EXE.

rem Keep a deployable client archive beside the output directory.  It contains
rem only the desktop client and upload helpers; the server archive is built by
rem server\build_server.bat.
set "CLIENT_ZIP=%ROOT%dist\%APP_NAME%_%BUILD_MODE%.zip"
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%verify_client_runtime.ps1" -Executable "%PACKAGE_DIR%\%APP_NAME%.exe" -ReportDirectory "%WORK_ROOT%\runtime-check"
if errorlevel 1 goto :failed
if exist "%CLIENT_ZIP%" del /q "%CLIENT_ZIP%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path '%PACKAGE_DIR%\*' -DestinationPath '%CLIENT_ZIP%' -CompressionLevel Optimal"
if errorlevel 1 goto :failed

echo [5/5] Build complete
echo [DONE] Output: %PACKAGE_DIR%
echo [DONE] Executable: %PACKAGE_DIR%\%APP_NAME%.exe
echo [DONE] Client archive: %CLIENT_ZIP%
if /I "%BUILD_MODE%"=="onefile" echo [NOTE] For faster startup run: build_exe.bat --onedir
exit /b 0

:help
echo Usage:
echo   build_exe.bat                  Build folder mode with external resources
echo   build_exe.bat --onefile        Build optional self-extracting EXE
echo   build_exe.bat --onedir         Same as the default
echo   build_exe.bat --skip-install   Do not install dependencies
exit /b 0

:python_missing
echo [ERROR] Python 3.11 was not found for building.
echo Set LIMING_PYTHON_EXE or install Python 3.11 and retry.
exit /b 1

:source_missing
echo [ERROR] liming_maze_assistant.py was not found.
exit /b 1

:requirements_missing
echo [ERROR] requirements.txt was not found.
exit /b 1

:failed
echo [ERROR] Build failed. Keep the complete output above.
exit /b 1
