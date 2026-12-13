@echo off
rem 双击启动烤肉工作台。第一次运行会在这个文件夹里准备运行环境（需要联网，几分钟），之后直接打开窗口。
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" if exist ".venv\ready.txt" goto start

echo.
echo  第一次运行：正在准备运行环境，只需要做这一次。
echo  需要联网下载组件（约 2 GB，含显卡识别所需的运行库），请不要关闭这个窗口。
echo.

set "PY="
py -3.10 -c "import sys" >nul 2>nul && set "PY=py -3.10"
if not defined PY py -3.11 -c "import sys" >nul 2>nul && set "PY=py -3.11"
if not defined PY py -3.12 -c "import sys" >nul 2>nul && set "PY=py -3.12"
if not defined PY python -c "import sys; raise SystemExit(0 if (3,10) <= sys.version_info[:2] <= (3,12) else 1)" >nul 2>nul && set "PY=python"
if not defined PY (
  echo  没有找到 Python 3.10 - 3.12。
  echo  请先安装 Python 3.10（https://www.python.org/downloads/ ，安装时勾选 "Add python.exe to PATH"），然后再双击本文件。
  echo.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo  [1/2] 建立独立的运行环境…
  %PY% -m venv .venv || goto failed
)
echo  [2/2] 安装组件…
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt || goto failed
echo ok> ".venv\ready.txt"
echo.
echo  准备完成。

:start
if not exist "studio\static\index.html" (
  echo.
  echo  缺少界面文件（studio\static）。
  echo  如果这是从源码仓库直接下载的：请改用发布包，或者安装 Node.js 后在 web 文件夹里运行 npm install 和 npm run build。
  echo.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -X utf8 -m studio %*
exit /b 0

:failed
echo.
echo  准备运行环境时出错了（上面有具体的错误信息）。多数情况是网络问题，重新双击本文件会从中断的地方继续。
echo.
pause
exit /b 1
