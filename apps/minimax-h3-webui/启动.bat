@echo off
cd /d "%~dp0"
setlocal enabledelayedexpansion

set "PYVER=3.12.10"
set "MIRROR=https://mirrors.huaweicloud.com/python/%PYVER%/python-%PYVER%-amd64.exe"
set "OFFICIAL=https://www.python.org/ftp/python/%PYVER%/python-%PYVER%-amd64.exe"

echo ============================================================
echo   MiniMax H3 . ComfyUI 工作台
echo ============================================================
echo.
echo [1/2] 正在查找 Python ...

call :findpy
if defined PY goto launch

echo     PATH 里没有，也没在常见位置找到
echo.
echo   本工具需要 Python 3.9+（约 27MB，安装到当前用户目录，
echo   不需要管理员权限，不影响系统其他软件）。
echo.
set "ANS="
set /p "ANS=  [Y] 自动下载安装      [N] 我自己装      请选择 (Y/N): "
if /i not "!ANS!"=="Y" goto manual

call :install
if errorlevel 1 goto end
echo.
echo     重新查找 Python ...
call :findpy
if defined PY goto launch
echo.
echo [X] 安装完成但仍找不到 Python。请重启电脑后再双击本文件。
goto end

:launch
echo     找到：!PY!
"!PY!" --version
echo.
echo [2/2] 正在启动，浏览器会自动打开 ...
echo.
"!PY!" run.py
goto end

:manual
echo.
echo   请到 https://www.python.org/downloads/ 下载 Python 3.9 或更高版本，
echo   安装时务必勾选 "Add python.exe to PATH"，
echo   装完重启一次电脑，再双击本文件。
goto end


rem ==================== 子程序 ====================

:findpy
rem 先问 PATH；PATH 里没有（比如刚装完没重启，explorer 还拿着旧环境变量）
rem 就去常见安装位置直接捞 python.exe，捞到就用绝对路径启动
set "PY="
for /f "delims=" %%P in ('where python 2^>nul') do if not defined PY set "PY=%%P"
if not defined PY for /f "delims=" %%P in ('where py 2^>nul') do if not defined PY set "PY=%%P"
if defined PY exit /b 0
for /f "delims=" %%P in ('dir /b /s "%LocalAppData%\Programs\Python\python.exe" 2^>nul') do if not defined PY set "PY=%%P"
if not defined PY for /f "delims=" %%P in ('dir /b /s "%ProgramFiles%\Python*\python.exe" 2^>nul') do if not defined PY set "PY=%%P"
if not defined PY for /f "delims=" %%P in ('dir /b /s "C:\Python*\python.exe" 2^>nul') do if not defined PY set "PY=%%P"
exit /b 0

:install
set "TMPEXE=%TEMP%\python-%PYVER%-amd64.exe"
if exist "!TMPEXE!" del "!TMPEXE!" >nul 2>nul
echo.
echo     正在下载 Python %PYVER%（约 27MB）...
where curl >nul 2>nul
if errorlevel 1 goto trycertutil

curl -fL --connect-timeout 20 --retry 1 -o "!TMPEXE!" "%MIRROR%"
call :sizeok
if not errorlevel 1 goto runinstaller
echo     国内镜像没下动，改用官方源 ...
curl -fL --connect-timeout 20 --retry 1 -o "!TMPEXE!" "%OFFICIAL%"
call :sizeok
if not errorlevel 1 goto runinstaller

:trycertutil
echo     改用 certutil 下载 ...
certutil -urlcache -split -f "%MIRROR%" "!TMPEXE!" >nul 2>nul
call :sizeok
if not errorlevel 1 goto runinstaller
certutil -urlcache -split -f "%OFFICIAL%" "!TMPEXE!" >nul 2>nul
call :sizeok
if not errorlevel 1 goto runinstaller
echo.
echo [X] 下载失败，多半是网络不通或被安全软件拦了。
echo     请手动到 https://www.python.org/downloads/ 安装 Python 3.9+。
exit /b 1

:runinstaller
echo     正在安装（约一分钟，请勿关闭窗口）...
rem InstallAllUsers=0 装进当前用户目录，不用管理员权限
start /wait "" "!TMPEXE!" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
del "!TMPEXE!" >nul 2>nul
echo     安装完成。
exit /b 0

:sizeok
rem 下崩了也可能留下个几 KB 的残包，按大小判真伪
if not exist "!TMPEXE!" exit /b 1
for %%A in ("!TMPEXE!") do if %%~zA GEQ 20000000 exit /b 0
del "!TMPEXE!" >nul 2>nul
exit /b 1


:end
echo.
echo ------------------------------------------------------------
echo   程序已退出。若上面有报错，把整个窗口截图发回来。
echo ------------------------------------------------------------
pause
