@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
echo Starting battle records and client update service on port 15565...
echo Version auto-import is configured in server_settings.json beside the server.
echo Default client folder: client_versions
if exist "%~dp0liming_battle_records_server.exe" goto :run_exe
set "PYTHON_EXE=%USERPROFILE%\.pyenv\pyenv-win\versions\3.11.0\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=python"
"%PYTHON_EXE%" "%~dp0battle_records_server.py" --host 0.0.0.0 --port 15565 --db "%~dp0data\battle_records.sqlite3" %*
goto :done

:run_exe
"%~dp0liming_battle_records_server.exe" --host 0.0.0.0 --port 15565 --db "%~dp0data\battle_records.sqlite3" %*

:done
if errorlevel 1 pause
endlocal
