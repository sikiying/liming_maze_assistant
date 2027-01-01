@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

set "PYTHON_EXE=%USERPROFILE%\.pyenv\pyenv-win\versions\3.11.0\python.exe"
set "PYTHONUTF8=1"
if exist "%~dp0.build_tcl\tcl8.6\init.tcl" set "TCL_LIBRARY=%~dp0.build_tcl\tcl8.6"
if exist "%~dp0.build_tcl\tk8.6\tk.tcl" set "TK_LIBRARY=%~dp0.build_tcl\tk8.6"

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Python 3.11.0 was not found:
    echo         %PYTHON_EXE%
    pause
    exit /b 1
)

if /I "%~1"=="--check" (
    "%PYTHON_EXE%" -c "import liming_maze_assistant; print('[CHECK] start.bat and Python imports are OK')"
    exit /b %ERRORLEVEL%
)

if /I "%~1"=="--help" (
    echo Usage: start.bat [--serial emulator-5554]
    echo        start.bat [--device emulator-5554]
    echo        start.bat emulator-5554
    echo Multiple copies can run together; give each copy its own ADB serial.
    exit /b 0
)

"%PYTHON_EXE%" "%~dp0liming_maze_assistant.py" %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" pause
exit /b %EXIT_CODE%
