@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PYTHON_EXE=%USERPROFILE%\.pyenv\pyenv-win\versions\3.11.0\python.exe"
set "TUNA_INDEX=https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple"
set "OFFICIAL_INDEX=https://pypi.org/simple"
set "ACTIVE_INDEX=%TUNA_INDEX%"
set "REQUIREMENTS=%~dp0requirements.txt"

if not exist "%PYTHON_EXE%" goto :python_missing
if not exist "%REQUIREMENTS%" goto :requirements_missing

echo [1/4] Python runtime
"%PYTHON_EXE%" --version
if errorlevel 1 goto :failed

echo [INFO] Python executable: %PYTHON_EXE%
echo [INFO] Requirements: %REQUIREMENTS%
echo [INFO] Preferred package index: %TUNA_INDEX%

if /I "%~1"=="--check" goto :check_ok

echo.
echo [2/4] Check the package index and configure pip
"%PYTHON_EXE%" -m pip index versions numpy --index-url "%TUNA_INDEX%" --timeout 30 --retries 2 >nul 2>&1
if not errorlevel 1 goto :index_ready
echo [WARN] The Tsinghua index is not reachable from this computer.
echo [INFO] Trying the official PyPI index instead.
set "ACTIVE_INDEX=%OFFICIAL_INDEX%"
"%PYTHON_EXE%" -m pip index versions numpy --index-url "%OFFICIAL_INDEX%" --timeout 30 --retries 2 >nul 2>&1
if errorlevel 1 goto :index_failed

:index_ready
echo [INFO] Active package index: %ACTIVE_INDEX%
"%PYTHON_EXE%" -m pip config set global.index-url "%ACTIVE_INDEX%"
if errorlevel 1 goto :failed

echo.
echo [3/4] Upgrade pip and install every project dependency
"%PYTHON_EXE%" -m pip install --index-url "%ACTIVE_INDEX%" --timeout 60 --retries 5 --upgrade pip
if errorlevel 1 goto :failed
"%PYTHON_EXE%" -m pip install --index-url "%ACTIVE_INDEX%" --timeout 60 --retries 5 --no-cache-dir --prefer-binary -r "%REQUIREMENTS%"
if errorlevel 1 goto :failed

echo.
echo [4/4] Verify imports
"%PYTHON_EXE%" -c "import tkinter; import cv2; import numpy; import PIL; import UnityPy; import msgpack; import mitmproxy; from Crypto.Cipher import AES; from rapidocr_onnxruntime import RapidOCR; print('OpenCV:', cv2.__version__); print('NumPy:', numpy.__version__); print('Pillow:', PIL.__version__); print('UnityPy:', getattr(UnityPy, '__version__', 'installed')); print('MessagePack:', msgpack.__version__); print('PyCryptodome: installed'); print('mitmproxy: installed'); print('RapidOCR: installed'); print('Tkinter: installed')"
if errorlevel 1 goto :failed

echo.
echo [DONE] All dependencies were installed and verified.
pause
exit /b 0

:check_ok
echo [CHECK] Batch parsing, Python path and requirements path are OK.
exit /b 0

:python_missing
echo [ERROR] Python 3.11.0 was not found:
echo         %PYTHON_EXE%
echo Run: pyenv install 3.11.0
echo Run: pyenv global 3.11.0
pause
exit /b 1

:requirements_missing
echo [ERROR] requirements.txt was not found:
echo         %REQUIREMENTS%
pause
exit /b 1

:index_failed
echo [ERROR] Neither the Tsinghua mirror nor official PyPI returned the numpy index.
echo Check DNS, HTTPS proxy, firewall and system date, then try again.
pause
exit /b 1

:failed
echo.
echo [ERROR] Installation or import verification failed.
echo Keep the complete output above for troubleshooting.
pause
exit /b 1
