@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
if exist "%~dp0.build_tcl\tcl8.6\init.tcl" set "TCL_LIBRARY=%~dp0.build_tcl\tcl8.6"
if exist "%~dp0.build_tcl\tk8.6\tk.tcl" set "TK_LIBRARY=%~dp0.build_tcl\tk8.6"
set "ANALYSIS_PYTHON="
if defined LIMING_PYTHON_EXE if exist "%LIMING_PYTHON_EXE%" set "ANALYSIS_PYTHON=%LIMING_PYTHON_EXE%"
if not defined ANALYSIS_PYTHON if exist "%~dp0.build_venv\Scripts\python.exe" set "ANALYSIS_PYTHON=%~dp0.build_venv\Scripts\python.exe"
if not defined ANALYSIS_PYTHON if exist "%USERPROFILE%\.pyenv\pyenv-win\versions\3.11.0\python.exe" set "ANALYSIS_PYTHON=%USERPROFILE%\.pyenv\pyenv-win\versions\3.11.0\python.exe"
if not defined ANALYSIS_PYTHON set "ANALYSIS_PYTHON=python"
"%ANALYSIS_PYTHON%" "%~dp0battle_analysis_app.py" %*
if errorlevel 1 pause
