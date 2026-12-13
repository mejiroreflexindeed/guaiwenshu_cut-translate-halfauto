@echo off
setlocal
set "roast_python=python"
if exist "%~dp0.venv\Scripts\python.exe" set "roast_python=%~dp0.venv\Scripts\python.exe"
"%roast_python%" -B -X utf8 "%~dp0app\tools\quick_roast.py" %*
set "roast_result=%errorlevel%"
if not "%roast_result%"=="0" pause
exit /b %roast_result%
