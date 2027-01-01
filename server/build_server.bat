@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0.."
set "ROOT=%CD%"
set "PYTHON_EXE="
if defined LIMING_PYTHON_EXE if exist "%LIMING_PYTHON_EXE%" set "PYTHON_EXE=%LIMING_PYTHON_EXE%"
if not defined PYTHON_EXE if exist "%ROOT%\.build_venv\Scripts\python.exe" set "PYTHON_EXE=%ROOT%\.build_venv\Scripts\python.exe"
if not defined PYTHON_EXE if exist "%USERPROFILE%\.pyenv\pyenv-win\versions\3.11.0\python.exe" set "PYTHON_EXE=%USERPROFILE%\.pyenv\pyenv-win\versions\3.11.0\python.exe"
if not defined PYTHON_EXE for /f "delims=" %%P in ('where python 2^>nul') do if not defined PYTHON_EXE set "PYTHON_EXE=%%P"
if not defined PYTHON_EXE goto :python_missing

"%PYTHON_EXE%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 goto :pyinstaller_missing

set "PACKAGE_DIR=%ROOT%\dist\battle_records_server_windows"
set "WORK_DIR=%ROOT%\build\pyinstaller_battle_records_server"
if not exist "%PACKAGE_DIR%" mkdir "%PACKAGE_DIR%"
if not exist "%WORK_DIR%" mkdir "%WORK_DIR%"

"%PYTHON_EXE%" -m PyInstaller --noconfirm --clean --onefile --console --name liming_battle_records_server --paths "%ROOT%" --distpath "%PACKAGE_DIR%" --workpath "%WORK_DIR%" --specpath "%WORK_DIR%" "%ROOT%\server\battle_records_server.py"
if errorlevel 1 goto :failed
if not exist "%PACKAGE_DIR%\liming_battle_records_server.exe" goto :failed
copy /Y "%ROOT%\server\start_server.bat" "%PACKAGE_DIR%\start_server.bat" >nul
copy /Y "%ROOT%\server\README.md" "%PACKAGE_DIR%\README.md" >nul
if not exist "%PACKAGE_DIR%\server_settings.json" copy /Y "%ROOT%\server\server_settings.json" "%PACKAGE_DIR%\server_settings.json" >nul
if not exist "%PACKAGE_DIR%\client_versions" mkdir "%PACKAGE_DIR%\client_versions"
copy /Y "%ROOT%\server\battle_quests.json" "%PACKAGE_DIR%\battle_quests.json" >nul
copy /Y "%ROOT%\server\team_presets.json" "%PACKAGE_DIR%\team_presets.json" >nul
copy /Y "%ROOT%\priwiki_character_names.json" "%PACKAGE_DIR%\priwiki_character_names.json" >nul
if exist "%ROOT%\server\updates" xcopy "%ROOT%\server\updates" "%PACKAGE_DIR%\updates\" /E /I /Y /Q >nul

"%PYTHON_EXE%" -c "from pathlib import Path; import zipfile; root=Path(r'%PACKAGE_DIR%'); target=root.parent/'battle_records_server_windows.zip'; names=('liming_battle_records_server.exe','start_server.bat','README.md','server_settings.json','battle_quests.json','team_presets.json','priwiki_character_names.json'); z=zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED); [z.write(root/name,name) for name in names]; z.writestr('client_versions/',''); [z.write(p,p.relative_to(root).as_posix()) for p in (root/'updates').rglob('*') if p.is_file() and '.work' not in p.relative_to(root/'updates').parts]; z.close(); print('[DONE]',target)"
if errorlevel 1 goto :failed
echo [DONE] Windows server package: %ROOT%\dist\battle_records_server_windows.zip
exit /b 0

:python_missing
echo [ERROR] Python was not found.
exit /b 1
:pyinstaller_missing
echo [ERROR] PyInstaller was not found. Install it with: python -m pip install pyinstaller
exit /b 1
:failed
echo [ERROR] Server build failed.
exit /b 1
